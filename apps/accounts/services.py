import datetime
import hashlib
import secrets

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts import roles
from apps.accounts.models import ApiToken, User
from apps.accounts.roles import require
from apps.audit.services import record
from apps.core import values
from apps.core.errors import Conflict, ServiceError, get_or_404

TOKEN_DAYS = 90
ROLE_NAMES = [role for role, _ in roles.CHOICES]


def _set_checked_password(user, password):
    try:
        validate_password(password or "", user)
    except ValidationError as error:
        raise ServiceError(" ".join(error.messages), details={"field": "password"})
    user.set_password(password)


@transaction.atomic
def create_user(actor, *, username, password, role, first_name="", last_name=""):
    require(actor, "users.manage")
    user = User(
        username=values.text(username, "username", 150, required=True),
        role=values.choice(role, "role", ROLE_NAMES),
        first_name=values.text(first_name, "first name", 150),
        last_name=values.text(last_name, "last name", 150),
    )
    _set_checked_password(user, password)
    try:
        with transaction.atomic():
            user.save()
    except IntegrityError:
        raise Conflict("That username is already taken.", code="DUPLICATE")
    record(actor, "user.created", user, after={"username": user.username, "role": user.role})
    return user


@transaction.atomic
def update_user(actor, user_id, *, role=None, is_active=None, password=None):
    require(actor, "users.manage")
    # Lock all administrators so two changes cannot remove the last one.
    admins = list(User.objects.select_for_update().filter(role=roles.ADMIN, is_active=True).order_by("id"))
    user = get_or_404(User.objects.select_for_update(), id=user_id)
    before = {"role": user.role, "is_active": user.is_active}
    if role:
        user.role = values.choice(role, "role", ROLE_NAMES)
    if is_active is not None:
        user.is_active = bool(is_active)
    if password:
        _set_checked_password(user, password)
        user.failed_logins, user.locked_until = 0, None
    was_admin = any(admin.id == user.id for admin in admins)
    if was_admin and len(admins) == 1 and (user.role != roles.ADMIN or not user.is_active):
        raise Conflict("The last active administrator cannot be removed.")
    user.save()
    after = {"role": user.role, "is_active": user.is_active, "password_changed": bool(password)}
    record(actor, "user.updated", user, before=before, after=after)
    return user


def _hash(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


@transaction.atomic
def issue_token(actor, name):
    """Returns (token row, secret). The secret is shown once and never stored."""
    require(actor, "assistant.use")
    secret = "st_" + secrets.token_urlsafe(32)
    token = ApiToken.objects.create(
        user=actor,
        name=values.text(name, "name", 60, required=True),
        token_hash=_hash(secret),
        expires_at=timezone.now() + datetime.timedelta(days=TOKEN_DAYS),
    )
    record(actor, "token.issued", token, after={"name": token.name})
    return token, secret


@transaction.atomic
def revoke_token(actor, token_id):
    token = get_or_404(ApiToken.objects.select_for_update(), id=token_id)
    if token.user_id != actor.id:
        require(actor, "users.manage")
    if token.revoked_at is None:
        token.revoked_at = timezone.now()
        token.save(update_fields=["revoked_at"])
        record(actor, "token.revoked", token)


def user_for_token(secret):
    """The active user owning a valid token, or None."""
    token = (
        ApiToken.objects.select_related("user")
        .filter(token_hash=_hash(secret or ""), revoked_at__isnull=True, expires_at__gt=timezone.now())
        .first()
    )
    if token is None or not token.user.is_active:
        return None
    return token.user

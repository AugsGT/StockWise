"""Roles, sign-in locking, tokens and user management."""

from datetime import timedelta

import pytest
from django.contrib.auth import authenticate
from django.utils import timezone

from apps.accounts import roles, services as accounts
from apps.accounts.auth import LOCK_MINUTES, MAX_FAILURES
from apps.accounts.models import ApiToken
from apps.audit.models import AuditEvent
from apps.core import config_values
from apps.core.errors import Conflict, PermissionDenied, ServiceError
from tests.conftest import PASSWORD


def sign_in(password=PASSWORD, username="cashier"):
    return authenticate(None, username=username, password=password)


def test_repeated_failures_lock_the_account_for_a_while(shop):
    for _ in range(MAX_FAILURES):
        assert sign_in("wrong") is None
    assert sign_in() is None
    assert AuditEvent.objects.filter(action="user.locked").exists()
    shop.cashier.refresh_from_db()
    shop.cashier.locked_until = timezone.now() - timedelta(minutes=LOCK_MINUTES)
    shop.cashier.save()
    assert sign_in() == shop.cashier


def test_a_success_resets_the_failure_count(shop):
    for _ in range(MAX_FAILURES - 1):
        sign_in("wrong")
    assert sign_in()
    sign_in("wrong")
    assert sign_in()


def test_unknown_and_disabled_users_cannot_sign_in(shop):
    assert sign_in(username="nobody") is None
    accounts.update_user(shop.admin, shop.cashier.id, is_active=False)
    assert sign_in() is None


def test_passwords_are_hashed(shop):
    assert PASSWORD not in shop.cashier.password


def test_only_administrators_manage_users_and_settings(shop):
    for actor in [shop.manager, shop.cashier, shop.stock]:
        with pytest.raises(PermissionDenied):
            accounts.create_user(actor, username="x", password=PASSWORD, role=roles.ADMIN)
        with pytest.raises(PermissionDenied):
            config_values.set_value(actor, "return_window_days", "5")
    with pytest.raises(ServiceError):
        accounts.create_user(shop.admin, username="weak", password="1234", role=roles.CASHIER)
    with pytest.raises(ServiceError):
        accounts.create_user(shop.admin, username="odd", password=PASSWORD, role="OWNER")


def test_the_last_administrator_stays(shop):
    for change in [{"is_active": False}, {"role": roles.MANAGER}]:
        with pytest.raises(Conflict):
            accounts.update_user(shop.admin, shop.admin.id, **change)


def test_settings_are_validated_and_audited(shop):
    with pytest.raises(ServiceError):
        config_values.set_value(shop.admin, "return_window_days", "-1")
    with pytest.raises(ServiceError):
        config_values.set_value(shop.admin, "no_such_setting", "1")
    config_values.set_value(shop.admin, "return_window_days", "5")
    assert config_values.get("return_window_days") == 5
    assert AuditEvent.objects.filter(actor=shop.admin, action__startswith="setting").exists()


def test_tokens_expire_are_stored_hashed_and_belong_to_their_owner(shop):
    token, secret = accounts.issue_token(shop.manager, "laptop")
    assert secret not in token.token_hash and accounts.user_for_token(secret) == shop.manager
    assert accounts.user_for_token("") is None
    with pytest.raises(PermissionDenied):
        accounts.revoke_token(shop.cashier, token.id)
    ApiToken.objects.filter(id=token.id).update(expires_at=timezone.now())
    assert accounts.user_for_token(secret) is None

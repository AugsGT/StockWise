"""Password sign-in with a temporary lock after repeated failures."""

import datetime

from django.contrib.auth.backends import ModelBackend
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.audit.services import record

MAX_FAILURES = 5
LOCK_MINUTES = 15


class LockingBackend(ModelBackend):
    @transaction.atomic
    def authenticate(self, request, username=None, password=None, **kwargs):
        # The row lock stops parallel guesses from escaping the failure count.
        user = User.objects.select_for_update().filter(username=username).first()
        if user and user.locked_until and user.locked_until > timezone.now():
            return None
        result = super().authenticate(request, username=username, password=password, **kwargs)
        if user is None:
            return result
        if result is None:
            user.failed_logins += 1
            if user.failed_logins >= MAX_FAILURES:
                user.failed_logins = 0
                user.locked_until = timezone.now() + datetime.timedelta(minutes=LOCK_MINUTES)
                record(None, "user.locked", user)
            user.save(update_fields=["failed_logins", "locked_until"])
        elif user.failed_logins or user.locked_until:
            user.failed_logins, user.locked_until = 0, None
            user.save(update_fields=["failed_logins", "locked_until"])
        return result

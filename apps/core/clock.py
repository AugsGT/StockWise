"""The single source of the current time, so tests and demo data can set it."""

import contextvars
from contextlib import contextmanager

from django.utils import timezone

_frozen = contextvars.ContextVar("frozen_now", default=None)


def now():
    return _frozen.get() or timezone.now()


def today():
    """The current business date in the store timezone."""
    return timezone.localtime(now()).date()


@contextmanager
def freeze(moment):
    token = _frozen.set(moment)
    try:
        yield
    finally:
        _frozen.reset(token)

"""Who is calling: used by the audit log."""

import contextvars
from contextlib import contextmanager

channel = contextvars.ContextVar("channel", default="ui")
request_id = contextvars.ContextVar("request_id", default="")


@contextmanager
def use_channel(name):
    token = channel.set(name)
    try:
        yield
    finally:
        channel.reset(token)

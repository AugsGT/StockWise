"""Runs one tool call: permission, validation, result envelope, errors and the log."""

import json
import logging
import time

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from pydantic import ValidationError

from apps.accounts.roles import require
from apps.assistant.models import ToolCall
from apps.assistant.tools import TOOLS
from apps.audit.services import record
from apps.core import clock, context
from apps.core.errors import ServiceError

logger = logging.getLogger("store.assistant")
ERROR_CODES = {
    "VALIDATION_ERROR", "PERMISSION_DENIED", "NOT_FOUND", "INSUFFICIENT_DATA", "INVALID_STATE",
    "QUERY_TOO_LARGE",
}


def _plain(data):
    return json.loads(json.dumps(data, cls=DjangoJSONEncoder))


def _clean(value):
    """PostgreSQL cannot store NUL characters, so they are replaced."""
    if isinstance(value, str):
        return value.replace("\x00", "\ufffd")
    if isinstance(value, dict):
        return {_clean(key): _clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value


def _error(code, message, details=None):
    return {"code": code, "message": message, "details": details or {}}


def _execute(user, name, arguments):
    tool = TOOLS.get(name)
    if tool is None:
        return _error("NOT_FOUND", "There is no such tool.")
    require(user, "assistant.use")
    for permission in tool.permissions:
        require(user, permission)
    if _clean(arguments) != arguments:
        return _error("VALIDATION_ERROR", "The arguments contain an invalid character.")
    try:
        # Validated as JSON, so that dates may arrive as text and nothing else is converted.
        checked = tool.arguments.model_validate_json(json.dumps(arguments))
    except ValidationError as error:
        fields = [
            {"field": ".".join(str(part) for part in item["loc"]), "message": item["msg"]}
            for item in error.errors()
        ]
        return _error("VALIDATION_ERROR", "The arguments are not valid.", {"fields": fields})
    result = tool.run(user, checked)
    return {"as_of": clock.now(), "timezone": settings.TIME_ZONE, **result}


def run_tool(user, name, arguments, channel):
    """Returns (result, is_error). Every call is logged, including refused ones."""
    arguments = {} if arguments is None else arguments
    started = time.monotonic()
    with context.use_channel(channel):
        try:
            result = _execute(user, name, arguments)
        except ServiceError as error:
            code = error.code if error.code in ERROR_CODES else "INVALID_STATE"
            result = _error(code, error.message, error.details)
        except Exception:
            logger.exception("tool %s failed", name)
            result = _error("INTERNAL_ERROR", "The tool failed. Nothing was changed.")
        failed = "code" in result
        result = _clean(_plain(result))
        ToolCall.objects.create(
            user=user, channel=channel, tool=_clean(str(name))[:60], arguments=_clean(_plain(arguments)),
            result=result, error_code=result["code"] if failed else "",
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        record(user, "assistant.tool_called", after={
            "tool": _clean(str(name))[:60], "outcome": result["code"] if failed else "OK",
        })
    return result, failed

"""The API object, its authentication and its error format."""

import logging

from django.contrib.auth.decorators import login_required
from django.http import Http404
from ninja import NinjaAPI, Schema
from ninja.errors import AuthenticationError, HttpError, ValidationError
from ninja.security import HttpBearer, django_auth
from pydantic import ConfigDict

from apps.accounts import services as accounts
from apps.core import context
from apps.core.errors import ServiceError

logger = logging.getLogger("store.api")


class TokenAuth(HttpBearer):
    """Personal API tokens. Requests with a token do not use cookies, so need no CSRF token."""

    def authenticate(self, request, token):
        user = accounts.user_for_token(token)
        if user is not None:
            request.user = user
        return user


class Input(Schema):
    """Request bodies reject unknown fields. Values are validated by the services."""

    model_config = ConfigDict(extra="forbid", coerce_numbers_to_str=True)


api = NinjaAPI(
    title="Store API", version="1", auth=[TokenAuth(), django_auth], docs_decorator=login_required,
    urls_namespace="api",
)


def _error(request, code, message, status, details=None):
    return api.create_response(
        request,
        {"error": {"code": code, "message": message, "details": details or {},
                   "request_id": context.request_id.get()}},
        status=status,
    )


@api.exception_handler(ServiceError)
def service_error(request, error):
    return _error(request, error.code, error.message, error.status, error.details)


@api.exception_handler(ValidationError)
def invalid_request(request, error):
    fields = [{"field": ".".join(str(p) for p in item["loc"]), "message": item["msg"]} for item in error.errors]
    return _error(request, "VALIDATION_ERROR", "The request is not valid.", 400, {"fields": fields})


@api.exception_handler(AuthenticationError)
def not_signed_in(request, error):
    return _error(request, "NOT_AUTHENTICATED", "Sign in or send a valid token.", 401)


@api.exception_handler(Http404)
def not_found(request, error):
    return _error(request, "NOT_FOUND", "Not found.", 404)


@api.exception_handler(HttpError)
def http_error(request, error):
    code = "PERMISSION_DENIED" if error.status_code == 403 else "VALIDATION_ERROR"
    return _error(request, code, str(error), error.status_code)


@api.exception_handler(Exception)
def unexpected(request, error):
    logger.exception("unhandled API error (request %s)", context.request_id.get())
    return _error(request, "INTERNAL_ERROR", "Something went wrong. The change was not saved.", 500)


def idempotency_key(request):
    key = request.headers.get("Idempotency-Key", "").strip()
    if not key:
        raise ServiceError("Send an Idempotency-Key header.")
    return key

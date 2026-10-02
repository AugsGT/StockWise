"""Errors raised by services. Pages, the API and tools turn them into messages."""


class ServiceError(Exception):
    status = 400
    code = "VALIDATION_ERROR"

    def __init__(self, message, code=None, details=None, status=None):
        super().__init__(message)
        self.message = message
        self.code = code or self.code
        self.status = status or self.status
        self.details = details or {}

    def as_dict(self):
        return {"error": {"code": self.code, "message": self.message, "details": self.details}}


class NotFound(ServiceError):
    status = 404
    code = "NOT_FOUND"


class PermissionDenied(ServiceError):
    status = 403
    code = "PERMISSION_DENIED"


class Conflict(ServiceError):
    status = 409
    code = "INVALID_STATE"


def get_or_404(queryset, **filters):
    try:
        return queryset.get(**filters)
    except (queryset.model.DoesNotExist, ValueError, TypeError, OverflowError):
        name = str(queryset.model._meta.verbose_name)
        raise NotFound(f"{name[0].upper()}{name[1:]} not found.")

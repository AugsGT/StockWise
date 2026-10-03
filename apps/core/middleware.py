import uuid

from apps.core import context

POLICY = "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'; object-src 'none'"


class RequestContextMiddleware:
    """Tags audit events with a request ID and adds security headers."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        channel = "api" if request.path.startswith("/api/") else "ui"
        id_token = context.request_id.set(uuid.uuid4().hex)
        channel_token = context.channel.set(channel)
        try:
            response = self.get_response(request)
        finally:
            context.request_id.reset(id_token)
            context.channel.reset(channel_token)
        # The interactive API documentation page needs inline script.
        if not request.path.startswith("/api/v1/docs"):
            response["Content-Security-Policy"] = POLICY
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            response["Cache-Control"] = "no-store"
        return response

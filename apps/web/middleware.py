from django.shortcuts import render

from apps.core.errors import ServiceError


class ServiceErrorPages:
    """Shows a plain page when a service refuses a page request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        if isinstance(exception, ServiceError):
            return render(request, "error.html", {"error": exception}, status=exception.status)
        return None

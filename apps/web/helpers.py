"""Small pieces shared by all pages."""

import uuid
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import redirect

from apps.accounts.roles import require
from apps.core.errors import ServiceError

PAGE_SIZE = 50


def page(permission=None):
    """A view for signed-in users holding `permission`."""

    def decorate(view):
        @wraps(view)
        @login_required
        def wrapper(request, *args, **kwargs):
            if permission:
                require(request.user, permission)
            return view(request, *args, **kwargs)

        return wrapper

    return decorate


def attempt(request, action, success=""):
    """Runs a service call. Shows its error, or the success message. Returns (ok, result)."""
    try:
        result = action()
    except ServiceError as error:
        messages.error(request, error.message)
        return False, None
    if success:
        messages.success(request, success)
    return True, result


def act(request, action, success, to, *args):
    """For button forms: run the action, then go back to a page."""
    attempt(request, action, success)
    return redirect(to, *args)


def paginate(request, queryset):
    return Paginator(queryset, PAGE_SIZE).get_page(request.GET.get("page"))


def query_string(request):
    """The current filters, without the page number, for pagination links."""
    params = request.GET.copy()
    params.pop("page", None)
    return params.urlencode()


def new_key():
    """An idempotency key placed in a form, so submitting it twice acts once."""
    return uuid.uuid4().hex


def field(name, label, kind="text", value="", options=None, required=False, help=""):
    """Describes one input for templates/includes/fields.html."""
    if value is None:
        value = ""
    if options is not None:
        kind = "select"
        options = [(str(key), text) for key, text in options]
        value = str(value)
    return {
        "name": name, "label": label, "kind": kind, "value": value, "options": options,
        "required": required, "help": help,
    }


def choices(queryset, blank="Choose..."):
    return [("", blank)] + [(item.id, str(item)) for item in queryset]


def posted(request, names):
    """The named form values; checkboxes that are not ticked come back as ''."""
    return {name: request.POST.get(name, "") for name in names}


def posted_rows(request, names):
    """Rows from inputs that repeat: `line-qty`, `line-cost` and so on."""
    columns = [request.POST.getlist(f"line-{name}") for name in names]
    return [dict(zip(names, row)) for row in zip(*columns)]

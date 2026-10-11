"""Dashboard, users, settings, audit log and the user's own account."""

from django.conf import settings as django_settings
from django.contrib import messages
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth import update_session_auth_hash
from django.shortcuts import redirect, render

from apps.accounts import roles, services as accounts
from apps.accounts.models import ApiToken, User
from apps.analytics import queries as analytics
from apps.audit.models import AuditEvent
from apps.audit.services import record
from apps.catalog.models import Category, Product, TaxRate, Unit
from apps.core import config_values
from apps.core.errors import get_or_404
from apps.core.models import JobRun
from apps.inventory.models import GoodsReceipt
from apps.suppliers.models import Supplier
from apps.web.helpers import act, attempt, field, page, paginate, posted, query_string


def _setup_steps(user):
    """First-time setup for whoever may do it. Empty once the store has stock to sell."""
    steps = [
        ("catalog.manage", "Add categories, units and tax rates", "Every product needs one of each.",
         "reference-lists", lambda: all(m.objects.exists() for m in (Category, Unit, TaxRate))),
        ("catalog.manage", "Add your products", "Name, price and barcode.", "product-new", Product.objects.exists),
        ("suppliers.manage", "Add your suppliers", "Who you buy from.", "supplier-new", Supplier.objects.exists),
        ("receipt.override", "Enter your opening stock", 'Choose "Opening stock" as the type.', "receive",
         GoodsReceipt.objects.exists),
    ]
    result = [{"title": title, "help": help, "url": url, "done": done()}
              for permission, title, help, url, done in steps if user.can(permission)]
    return result if any(not step["done"] for step in result) else []


@page()
def dashboard(request):
    # Roles without reports access see the parts that match their work.
    context = {"currency": django_settings.CURRENCY, "setup": _setup_steps(request.user)}
    if request.user.can("stock.view"):
        data = analytics.dashboard()
        if not request.user.can("reports.view"):
            data["sales"] = data["stock_value"] = None
        context["data"] = data
        jobs = {}
        for run in JobRun.objects.all()[:50]:
            jobs.setdefault(run.name, run)
        context["jobs"] = jobs.values()
    return render(request, "dashboard.html", context)


def _user_fields(values, new):
    result = []
    if new:
        result += [
            field("username", "Username", value=values.get("username"), required=True),
            field("first_name", "First name", value=values.get("first_name")),
            field("last_name", "Last name", value=values.get("last_name")),
        ]
    result.append(field("role", "Role", value=values.get("role"), options=roles.CHOICES))
    result.append(field(
        "password", "Password" if new else "New password", "password", required=new,
        help="At least 10 characters." if new else "Leave blank to keep the current one.",
    ))
    if not new:
        result.append(field("is_active", "Active (may sign in)", "checkbox", value=values.get("is_active")))
    return result


@page("users.manage")
def user_list(request):
    values = {"role": roles.CASHIER}
    if request.method == "POST":
        values = posted(request, ["username", "first_name", "last_name", "role", "password"])
        ok, _ = attempt(request, lambda: accounts.create_user(request.user, **values), "User created.")
        if ok:
            return redirect("user-list")
    return render(request, "accounts/users.html", {
        "users": User.objects.all(), "fields": _user_fields(values, new=True),
    })


@page("users.manage")
def user_edit(request, user_id):
    target = get_or_404(User.objects, id=user_id)
    if request.method == "POST":
        ok, _ = attempt(request, lambda: accounts.update_user(
            request.user, user_id, role=request.POST.get("role"),
            is_active=bool(request.POST.get("is_active")), password=request.POST.get("password") or None,
        ), "User updated.")
        if ok:
            return redirect("user-list")
        target.refresh_from_db()
    values = {"role": target.role, "is_active": target.is_active}
    return render(request, "simple_form.html", {
        "title": f"User {target.username}", "fields": _user_fields(values, new=False), "back": "user-list",
    })


@page("settings.manage")
def settings_page(request):
    if request.method == "POST":
        key = request.POST.get("key", "")
        return act(
            request, lambda: config_values.set_value(request.user, key, request.POST.get("value", "")),
            "Setting saved.", "settings",
        )
    rows = config_values.all_settings()
    for row in rows:
        if row["kind"] == "int_list":
            row["value"] = ", ".join(str(v) for v in row["value"])
            row["default"] = ", ".join(str(v) for v in row["default"])
    return render(request, "accounts/settings.html", {"rows": rows})


@page("audit.view")
def audit_log(request):
    events = AuditEvent.objects.select_related("actor")
    action = request.GET.get("action", "").strip().replace("\x00", "")
    entity = request.GET.get("entity", "").strip().replace("\x00", "")
    entity_id = request.GET.get("id", "")
    if action:
        events = events.filter(action__icontains=action)
    if entity:
        events = events.filter(entity_type=entity)
    if entity_id.isdecimal() and len(entity_id) < 18:
        events = events.filter(entity_id=int(entity_id))
    return render(request, "accounts/audit.html", {
        "page": paginate(request, events), "query": query_string(request), "action": action,
    })


@page()
def account(request):
    """Password change and personal API tokens."""
    form = PasswordChangeForm(request.user)
    secret = None
    if request.method == "POST":
        what = request.POST.get("what")
        if what == "password":
            form = PasswordChangeForm(request.user, request.POST)
            if form.is_valid():
                form.save()
                update_session_auth_hash(request, request.user)
                record(request.user, "user.password_changed", request.user)
                messages.success(request, "Password changed.")
                return redirect("account")
        elif what == "token":
            ok, result = attempt(request, lambda: accounts.issue_token(request.user, request.POST.get("name")))
            if ok:
                # Shown once, on this response only.
                secret = result[1]
        elif what == "revoke":
            return act(
                request, lambda: accounts.revoke_token(request.user, request.POST.get("token_id")),
                "Token revoked.", "account",
            )
    return render(request, "accounts/account.html", {
        "form": form, "secret": secret,
        "tokens": ApiToken.objects.filter(user=request.user, revoked_at__isnull=True),
    })

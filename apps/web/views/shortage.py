"""The shortage investigation of one product, and the proposal a person may make from it."""

from django.shortcuts import redirect, render

from apps.accounts.roles import require
from apps.assistant import investigate, proposals
from apps.assistant.runner import run_tool
from apps.catalog import queries
from apps.core.errors import ServiceError, get_or_404
from apps.web.helpers import attempt, page

GROUPS = [
    ("SUPPORTED", "Contributing factors seen in the records"),
    ("CONTRADICTED", "Checked and not supported"),
    ("CANNOT_TELL", "Could not be checked"),
]


def _investigation(user, product):
    result, failed = run_tool(user, investigate.TOOL, {"product_id": product.id}, "web")
    if failed:
        raise ServiceError(result["message"], code=result["code"])
    return result


def _propose(user, product):
    """Investigates again, so the quantity is the current one and not one from the form."""
    require(user, "po.manage")
    advice = _investigation(user, product)["recommendation"]
    if advice["status"] != "REORDER":
        raise ServiceError("No order is recommended now. " + advice["reason"])
    return proposals.propose(
        user, advice["supplier_id"], [{"product_id": product.id, "quantity": advice["suggested_qty"]}],
        "From a shortage investigation",
    )


@page("assistant.use")
def product_shortage(request, product_id):
    product = get_or_404(queries.products(), id=product_id)
    if request.method == "POST":
        ok, _ = attempt(request, lambda: _propose(request.user, product),
                        "Proposal made. Nothing is created until you confirm it below.")
        return redirect("assistant") if ok else redirect("product-shortage", product.id)
    ok, result = attempt(request, lambda: _investigation(request.user, product))
    if not ok:
        return redirect("product-detail", product.id)
    findings = [
        (title, [f for f in result["findings"] if f["verdict"] == verdict]) for verdict, title in GROUPS
    ]
    return render(request, "catalog/shortage.html", {
        "product": product, "result": result, "advice": result["recommendation"],
        "status_text": investigate.STATUS[result["recommendation"]["status"]],
        "groups": [(title, items) for title, items in findings if items],
    })

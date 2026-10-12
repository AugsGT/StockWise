"""Purchasing and stocktaking."""

from django.shortcuts import redirect, render

from apps.catalog.models import Category, Product
from apps.core.errors import get_or_404
from apps.procurement import queries, replenishment, services as orders
from apps.procurement.models import PurchaseOrder, ReplenishmentRun
from apps.stocktake import services as stocktake
from apps.stocktake.models import StocktakeLine, StocktakeSession
from apps.suppliers.models import Supplier
from apps.web.helpers import (
    act, attempt, new_key, page, paginate, posted_rows, query_string,
)

ORDER_COLUMNS = ["product_id", "qty", "unit_cost"]


@page("po.view")
def order_list(request):
    status = request.GET.get("status", "")
    status = status if status in PurchaseOrder.STATUSES else ""
    return render(request, "procurement/orders.html", {
        "page": paginate(request, queries.orders(status)), "status": status,
        "statuses": PurchaseOrder.STATUSES, "overdue": queries.overdue_orders(),
        "query": query_string(request),
    })


@page("po.manage")
def order_form(request, order_id=None):
    order = get_or_404(queries.orders(), id=order_id) if order_id else None
    header = {
        "supplier_id": str(order.supplier_id) if order else request.GET.get("supplier", ""),
        "note": order.note if order else "",
        "version": order.version if order else "",
    }
    key = new_key()
    if request.method == "POST":
        header = {name: request.POST.get(name, "") for name in header}
        key = request.POST.get("key", "")
        rows = posted_rows(request, ORDER_COLUMNS)
        lines = [row for row in rows if row["product_id"] or row["qty"].strip()]
        if order:
            action = lambda: orders.update_order(
                request.user, order.id, version=header["version"], lines=lines, note=header["note"])
        else:
            action = lambda: orders.create_order(
                request.user, supplier_id=header["supplier_id"], lines=lines, note=header["note"],
                idempotency_key=key)
        ok, saved = attempt(request, action, "Draft saved.")
        if ok:
            return redirect("order-detail", saved.id)
    elif order:
        rows = [{"product_id": str(line.product_id), "qty": line.ordered_qty, "unit_cost": line.unit_cost}
                for line in order.lines.all()]
    else:
        rows = [dict.fromkeys(ORDER_COLUMNS, "")]
    return render(request, "procurement/order_form.html", {
        "order": order, "header": header, "rows": rows or [dict.fromkeys(ORDER_COLUMNS, "")], "key": key,
        "suppliers": Supplier.objects.filter(is_active=True),
        "products": Product.objects.filter(status=Product.ACTIVE).select_related("unit"),
    })


@page("po.view")
def order_detail(request, order_id):
    order = get_or_404(queries.orders().select_related("approved_by"), id=order_id)
    if request.method == "POST":
        data = request.POST
        what = data.get("what")
        user = request.user
        actions = {
            "approve": (lambda: orders.approve(user, order.id, data.get("version")), "Order approved."),
            "reopen": (lambda: orders.reopen(user, order.id), "Order is a draft again."),
            "submit": (lambda: orders.mark_submitted(user, order.id, data.get("expected_date")),
                       "Recorded as sent. The system did not send anything."),
            "confirm": (lambda: orders.confirm(user, order.id, data.get("expected_date")), "Confirmation recorded."),
            "cancel": (lambda: orders.cancel(user, order.id, data.get("reason")), "Order cancelled."),
            "close": (lambda: orders.close(user, order.id, data.get("reason")), "Order closed."),
        }
        if what in actions:
            return act(request, *actions[what], "order-detail", order.id)
    total = sum((line.ordered_qty * line.unit_cost for line in order.lines.all()), 0)
    status = order.status
    return render(request, "procurement/order.html", {
        "order": order, "total": total, "receipts": order.receipts.all(),
        "can_receive": status in PurchaseOrder.OUTSTANDING and request.user.can("receipt.post"),
        "can_cancel": status in ["DRAFT", "APPROVED", "SUBMITTED", "CONFIRMED"],
        "can_close": status in ["PARTIALLY_RECEIVED", "RECEIVED"],
    })


@page("po.manage")
def replenishment_list(request):
    if request.method == "POST":
        ok, run = attempt(request, lambda: replenishment.run(request.user, request.POST.get("key", "")))
        if ok:
            return redirect("replenishment-detail", run.id)
    runs = ReplenishmentRun.objects.select_related("run_by")
    return render(request, "procurement/replenishment.html", {
        "page": paginate(request, runs), "key": new_key(), "query": "",
    })


@page("po.manage")
def replenishment_detail(request, run_id):
    run = get_or_404(ReplenishmentRun.objects.select_related("run_by"), id=run_id)
    if request.method == "POST":
        selected = {
            rec_id: request.POST.get(f"qty-{rec_id}", "") for rec_id in request.POST.getlist("select")
        }
        ok, result = attempt(request, lambda: replenishment.create_drafts(request.user, run.id, selected))
        if ok:
            created, skipped = result
            if skipped:
                attempt(request, lambda: None, "Skipped, already on a draft: " + ", ".join(skipped))
            if created:
                attempt(request, lambda: None, f"{len(created)} draft order(s) created.")
                return redirect("order-list")
        return redirect("replenishment-detail", run.id)
    rows = run.recommendations.select_related("product__unit", "supplier", "po_line__purchase_order").order_by(
        "supplier__name", "product__name"
    )
    return render(request, "procurement/run.html", {"run": run, "rows": rows})


@page("stocktake.count")
def stocktake_list(request):
    if request.method == "POST":
        ok, session = attempt(request, lambda: stocktake.start(
            request.user, request.POST.get("name"), request.POST.get("category_id")), "Stocktake started.")
        if ok:
            return redirect("stocktake-detail", session.id)
        return redirect("stocktake-list")
    sessions = StocktakeSession.objects.select_related("category", "started_by", "approved_by")
    return render(request, "stocktake/list.html", {
        "page": paginate(request, sessions), "categories": Category.objects.all(), "query": "",
    })


@page("stocktake.count")
def stocktake_detail(request, session_id):
    session = get_or_404(StocktakeSession.objects.select_related("category", "approved_by"), id=session_id)
    lines = list(session.lines.select_related("product__unit", "batch", "counted_by"))
    if request.method == "POST":
        data = request.POST
        what = data.get("what")
        user = request.user
        if what == "approve":
            ok, result = attempt(request, lambda: stocktake.approve(user, session.id))
            if ok:
                if result[1]:
                    attempt(request, lambda: None,
                            "Nothing applied: some lines need a recount because stock moved.")
                else:
                    attempt(request, lambda: None, "Stocktake approved and stock updated.")
            return redirect("stocktake-detail", session.id)
        decisions = {
            line.id: (data.get(f"decision-{line.id}"), data.get(f"reason-{line.id}", ""))
            for line in lines if data.get(f"decision-{line.id}")
        }
        actions = {
            "count": (lambda: stocktake.count(
                user, session.id, {line.id: data.get(f"count-{line.id}") for line in lines
                                   if data.get(f"count-{line.id}", "").strip()}), "Counts saved."),
            "found": (lambda: stocktake.add_found_batch(
                user, session.id, product_id=data.get("product_id"), batch_number=data.get("batch_number"),
                qty=data.get("qty"), expiry_date=data.get("expiry_date")), "Found stock added."),
            "submit": (lambda: stocktake.submit(user, session.id), "Submitted for review."),
            "review": (lambda: stocktake.decide(user, session.id, decisions), "Decisions saved."),
            "cancel": (lambda: stocktake.cancel(user, session.id), "Stocktake cancelled. No stock changed."),
        }
        if what in actions:
            return act(request, *actions[what], "stocktake-detail", session.id)
    moved = stocktake.moved_batches(session) if session.status in StocktakeSession.ACTIVE else set()
    for line in lines:
        line.moved = line.batch_id in moved
        line.editable = session.status == "OPEN" or (
            session.status == "SUBMITTED" and line.decision == StocktakeLine.RECOUNT and not line.found
        )
    products = Product.objects.select_related("unit")
    if session.category:
        products = products.filter(category_id__in=stocktake.category_ids(session.category))
    return render(request, "stocktake/detail.html", {
        "session": session, "lines": lines, "products": products,
        "reviewer": request.user.can("stocktake.manage"),
        "any_editable": any(line.editable for line in lines),
    })

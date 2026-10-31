"""Stock, batches, receiving, wastage and expiry."""

from django.shortcuts import redirect, render

from apps.accounts.roles import require
from apps.catalog import queries as catalog
from apps.catalog.models import Product
from apps.core.errors import get_or_404
from apps.core.values import parse_int
from apps.expiry import services as expiry
from apps.expiry.models import ExpiryAlert
from apps.inventory import queries, services as inventory
from apps.inventory.models import Batch, GoodsReceipt, WastageRecord
from apps.procurement import receiving
from apps.procurement.models import PurchaseOrder
from apps.suppliers.models import Supplier
from apps.web.helpers import (
    act, attempt, field, new_key, page, paginate, posted, posted_rows, query_string,
)

RECEIPT_COLUMNS = ["po_line_id", "product_id", "qty", "unit_cost", "batch_number", "expiry_date", "mfg_date"]


@page("stock.view")
def stock_list(request):
    query = request.GET.get("q", "")
    current = paginate(request, catalog.search(query))
    return render(request, "inventory/stock.html", {
        "page": current, "rows": queries.stock_rows(current), "q": query, "query": query_string(request),
        "mismatches": queries.reconcile(),
    })


@page("stock.view")
def batch_list(request):
    show_empty = bool(request.GET.get("empty"))
    return render(request, "inventory/batches.html", {
        "page": paginate(request, queries.batches(with_stock=not show_empty)),
        "show_empty": show_empty, "query": query_string(request),
    })


@page("stock.view")
def batch_detail(request, batch_id):
    batch = get_or_404(
        Batch.objects.select_related("product__unit", "supplier", "receipt_line__receipt", "parent_batch"),
        id=batch_id,
    )
    if request.method == "POST":
        what = request.POST.get("what")
        key = request.POST.get("key", "")
        data = request.POST
        actions = {
            "wastage": (lambda: inventory.record_wastage(
                request.user, batch_id=batch.id, qty=data.get("qty"), reason_code=data.get("reason_code"),
                notes=data.get("notes"), idempotency_key=key), "Wastage recorded."),
            "adjust": (lambda: inventory.adjust_stock(
                request.user, batch_id=batch.id, qty=data.get("qty"), reason=data.get("reason"),
                idempotency_key=key), "Stock adjusted."),
            "hold": (lambda: inventory.set_hold_status(
                request.user, batch.id, data.get("status"), data.get("reason")), "Batch status changed."),
        }
        if what in actions:
            return act(request, *actions[what], "batch-detail", batch.id)
    movements = batch.movements.select_related(
        "actor", "receipt_line__receipt", "allocation__sale_line__sale", "return_line__sale_return",
        "wastage", "adjustment", "stocktake_line__session",
    )
    return render(request, "inventory/batch.html", {
        "batch": batch, "movements": movements, "key_waste": new_key(), "key_adjust": new_key(),
        "waste_fields": [
            field("qty", "Quantity", "number", required=True),
            field("reason_code", "Reason", options=[(r, r.replace("_", " ").title()) for r in inventory.MANUAL_REASONS]),
            field("notes", "Notes"),
        ],
        "adjust_fields": [
            field("qty", "Change (use a minus sign to reduce)", "number", required=True),
            field("reason", "Reason", required=True),
        ],
    })


@page("stock.view")
def receipt_list(request):
    receipts = GoodsReceipt.objects.select_related("supplier", "received_by", "purchase_order")
    return render(request, "inventory/receipts.html", {"page": paginate(request, receipts), "query": ""})


@page("stock.view")
def receipt_detail(request, receipt_id):
    receipt = get_or_404(
        GoodsReceipt.objects.select_related("supplier", "received_by", "reversed_by", "purchase_order"),
        id=receipt_id,
    )
    if request.method == "POST":
        return act(
            request, lambda: receiving.reverse_receipt(request.user, receipt.id, request.POST.get("reason")),
            "Receipt reversed.", "receipt-detail", receipt.id,
        )
    lines = receipt.lines.select_related("product__unit", "batch")
    return render(request, "inventory/receipt.html", {"receipt": receipt, "lines": lines})


@page("receipt.post")
def receive(request, order_id=None):
    order = None
    if order_id:
        order = get_or_404(PurchaseOrder.objects.select_related("supplier"), id=order_id)
    else:
        # Receiving without an order needs a manager.
        require(request.user, "receipt.override")
    header = {"kind": "PO" if order else "DIRECT", "supplier_id": "", "supplier_ref": "", "note": ""}
    key = new_key()
    if request.method == "POST":
        header.update(posted(request, ["supplier_ref", "note"]))
        if not order:
            header.update(posted(request, ["kind", "supplier_id"]))
            if header["kind"] == "PO":
                header["kind"] = "DIRECT"
        key = request.POST.get("key", "")
        rows = posted_rows(request, RECEIPT_COLUMNS)
        # Rows without a quantity are goods that did not arrive.
        lines = [row for row in rows if row["qty"].strip()]
        data = {**header, "lines": lines, "purchase_order_id": order.id if order else None,
                "supplier_id": order.supplier_id if order else header["supplier_id"]}
        ok, receipt = attempt(request, lambda: receiving.post_receipt(request.user, data, key), "Goods received.")
        if ok:
            return redirect("receipt-detail", receipt.id)
    elif order:
        rows = [
            {"po_line_id": line.id, "product_id": line.product_id, "qty": "", "unit_cost": line.unit_cost,
             "batch_number": "", "expiry_date": "", "mfg_date": "", "line": line}
            for line in order.lines.select_related("product__unit") if line.outstanding_qty > 0
        ]
    else:
        rows = [dict.fromkeys(RECEIPT_COLUMNS, "")]
    if order:
        lines_by_id = {str(line.id): line for line in order.lines.select_related("product__unit")}
        for row in rows:
            row["line"] = lines_by_id.get(str(row["po_line_id"]))
    return render(request, "inventory/receive.html", {
        "order": order, "header": header, "rows": rows, "key": key,
        "products": Product.objects.select_related("unit").exclude(status=Product.DISCONTINUED),
        "suppliers": Supplier.objects.filter(is_active=True),
    })


@page("stock.view")
def expiring(request):
    try:
        days = parse_int(request.GET.get("days") or 30, "days", minimum=0, maximum=3650)
    except Exception:
        days = 30
    batches = list(queries.expiring_batches(days))
    risks = expiry.risk_for_products({b.product_id for b in batches})
    for batch in batches:
        batch.risk = risks.get(batch.id)
    return render(request, "inventory/expiring.html", {
        "batches": batches, "days": days, "total": sum((b.value for b in batches), 0),
    })


@page("stock.view")
def expiry_alerts(request):
    if request.method == "POST":
        if request.POST.get("what") == "check":
            ok, result = attempt(request, lambda: expiry.run_check(request.user), "Expiry check finished.")
            return redirect("expiry-alerts")
        return act(
            request, lambda: expiry.decide(
                request.user, request.POST.get("alert_id"), request.POST.get("decision"), request.POST.get("note")),
            "Decision recorded.", "expiry-alerts",
        )
    status = "CLOSED" if request.GET.get("status") == "CLOSED" else "OPEN"
    alerts = ExpiryAlert.objects.filter(status=status).select_related("batch__product__unit", "decided_by")
    return render(request, "inventory/alerts.html", {
        "page": paginate(request, alerts), "status": status, "query": query_string(request),
        "decisions": ExpiryAlert.DECISIONS,
    })


@page("wastage.record")
def wastage_list(request):
    records = WastageRecord.objects.select_related("batch__product__unit", "recorded_by", "approved_by")
    return render(request, "inventory/wastage.html", {"page": paginate(request, records), "query": ""})

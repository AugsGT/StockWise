"""Order history and supplier delivery figures (docs/design/PRODUCT_REQUIREMENTS.md section 6.3)."""

from datetime import timedelta

from django.db.models import Prefetch
from django.utils import timezone

from apps.core import clock, config_values
from apps.inventory.models import GoodsReceipt, GoodsReceiptLine
from apps.procurement.models import PurchaseOrder

PERIOD_DAYS = 180
COMPLETED = [PurchaseOrder.RECEIVED, PurchaseOrder.CLOSED]


def orders(status=None, supplier_id=None):
    result = PurchaseOrder.objects.select_related("supplier", "created_by").prefetch_related("lines__product__unit")
    if status:
        result = result.filter(status=status)
    if supplier_id:
        result = result.filter(supplier_id=supplier_id)
    return result


def overdue_orders(supplier_id=None):
    """Sent orders past their expected date with nothing received."""
    result = orders(supplier_id=supplier_id).filter(
        status__in=[PurchaseOrder.SUBMITTED, PurchaseOrder.CONFIRMED], expected_date__lt=clock.today()
    )
    return result.order_by("expected_date")


def price_changes(supplier_id):
    """Per product: the latest received cost and the previous different one."""
    lines = (
        GoodsReceiptLine.objects.filter(receipt__supplier_id=supplier_id, receipt__status=GoodsReceipt.POSTED)
        .select_related("product", "receipt")
        .order_by("product__name", "product_id", "-receipt__received_at", "-id")
    )
    found = {}
    for line in lines:
        entry = found.get(line.product_id)
        if entry is None:
            found[line.product_id] = {"product": line.product, "latest": line.unit_cost, "previous": None}
        elif entry["previous"] is None and line.unit_cost != entry["latest"]:
            entry["previous"] = line.unit_cost
    return [row for row in found.values() if row["previous"] is not None]


def supplier_metrics(supplier_id):
    """Figures from the last 180 days, only with enough completed orders."""
    since = clock.now() - timedelta(days=PERIOD_DAYS)
    posted = Prefetch("receipts", GoodsReceipt.objects.filter(status="POSTED").order_by("received_at"))
    recent = list(
        PurchaseOrder.objects.filter(supplier_id=supplier_id, submitted_at__gte=since)
        .prefetch_related(posted, "lines")
    )
    completed = [order for order in recent if order.status in COMPLETED]
    needed = config_values.get("supplier_metrics_min_orders")
    result = {
        "period_days": PERIOD_DAYS,
        "completed_orders": len(completed),
        "orders_needed": needed,
        "enough_data": len(completed) >= needed,
        "average_delivery_days": None,
        "delayed_share": None,
        "fill_rate": None,
        "price_changes": price_changes(supplier_id),
    }
    if not result["enough_data"]:
        return result
    days, late, dated = [], 0, 0
    for order in recent:
        receipts = list(order.receipts.all())
        if not receipts:
            continue
        first = timezone.localtime(receipts[0].received_at).date()
        days.append((first - timezone.localtime(order.submitted_at).date()).days)
        if order.expected_date:
            dated += 1
            late += first > order.expected_date
    if days:
        result["average_delivery_days"] = round(sum(days) / len(days), 1)
    if dated:
        result["delayed_share"] = round(late / dated, 3)
    # Quantities of different units are not added; the rate is the average per line.
    rates = [
        min(float(line.received_qty / line.ordered_qty), 1.0)
        for order in completed for line in order.lines.all()
    ]
    if rates:
        result["fill_rate"] = round(sum(rates) / len(rates), 3)
    return result


def delivery_history(supplier_id=None, start=None, end=None, only_delayed=False):
    """One row per order that was sent to a supplier, newest first."""
    today = clock.today()
    result = orders(supplier_id=supplier_id).filter(submitted_at__isnull=False).prefetch_related(
        Prefetch("receipts", GoodsReceipt.objects.filter(status=GoodsReceipt.POSTED).order_by("received_at"))
    )
    if start:
        result = result.filter(submitted_at__date__gte=start)
    if end:
        result = result.filter(submitted_at__date__lte=end)
    rows = []
    for order in result:
        receipts = list(order.receipts.all())
        first = timezone.localtime(receipts[0].received_at).date() if receipts else None
        waiting = first is None and order.status in [PurchaseOrder.SUBMITTED, PurchaseOrder.CONFIRMED]
        overdue = bool(waiting and order.expected_date and order.expected_date < today)
        days_late = None
        if order.expected_date and first:
            days_late = max((first - order.expected_date).days, 0)
        elif overdue:
            days_late = (today - order.expected_date).days
        if only_delayed and not days_late:
            continue
        rows.append({"order": order, "first_received_on": first, "days_late": days_late, "is_overdue": overdue})
    return rows

"""Reports. Sales and returns are always shown on their own event dates."""

from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, F, Max, Sum
from django.db.models.functions import TruncDay, TruncMonth, TruncWeek

from apps.catalog.models import Product
from apps.core import clock
from apps.expiry.models import ExpiryAlert
from apps.forecasting import stats
from apps.forecasting.models import Forecast
from apps.inventory import queries as stock
from apps.inventory.models import Batch, GoodsReceiptLine, WastageRecord
from apps.procurement import queries as procurement
from apps.procurement.models import PurchaseOrder
from apps.sales.models import Sale, SaleLine, SaleReturn, SaleReturnLine

ZERO = Decimal("0")
PERIODS = {"day": TruncDay, "week": TruncWeek, "month": TruncMonth}


def sales_summary(start, end, period="day"):
    """One row per period: sales, returns and the net figure for that period."""
    truncate = PERIODS[period]
    rows = {}

    def row(key):
        return rows.setdefault(key, {
            "period": key, "sales": 0, "gross": ZERO, "discounts": ZERO, "tax": ZERO,
            "sales_total": ZERO, "returns": 0, "refunds": ZERO,
        })

    sales = (
        Sale.objects.filter(status=Sale.COMPLETED, business_date__range=(start, end))
        .annotate(period=truncate("business_date"))
        .values("period")
        .annotate(count=Count("id"), gross=Sum("subtotal"), discounts=Sum("discount_total"),
                  tax=Sum("tax_total"), total=Sum("grand_total"))
        .order_by()
    )
    for item in sales:
        target = row(item["period"])
        target.update(sales=item["count"], gross=item["gross"], discounts=item["discounts"],
                      tax=item["tax"], sales_total=item["total"])
    returns = (
        SaleReturn.objects.filter(business_date__range=(start, end))
        .annotate(period=truncate("business_date"))
        .values("period")
        .annotate(count=Count("id"), total=Sum("refund_total"))
        .order_by()
    )
    for item in returns:
        target = row(item["period"])
        target.update(returns=item["count"], refunds=item["total"])
    result = [rows[key] for key in sorted(rows, reverse=True)]
    for item in result:
        item["net"] = item["sales_total"] - item["refunds"]
    return result


def product_sales(start, end, product_ids=None):
    """{product_id: units sold, revenue} for completed sales in the range."""
    lines = SaleLine.objects.filter(sale__status=Sale.COMPLETED, sale__business_date__range=(start, end))
    if product_ids is not None:
        lines = lines.filter(product_id__in=product_ids)
    rows = lines.values("product_id").annotate(units=Sum("qty"), revenue=Sum("line_total")).order_by()
    return {row["product_id"]: row for row in rows}


def velocity(days=28, product_ids=None):
    """Units sold per calendar day over the last `days` complete days, best sellers first."""
    end = clock.today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    sold = product_sales(start, end, product_ids)
    returned = dict(
        SaleReturnLine.objects.filter(sale_return__business_date__range=(start, end))
        .values_list("allocation__sale_line__product_id")
        .annotate(units=Sum("qty"))
        .order_by()
    )
    products = Product.objects.select_related("unit").filter(status=Product.ACTIVE)
    if product_ids is not None:
        products = products.filter(id__in=product_ids)
    rows = []
    for product in products:
        item = sold.get(product.id, {})
        units = item.get("units") or ZERO
        rows.append({
            "product": product, "units": units, "revenue": item.get("revenue") or ZERO,
            "per_day": (units / days).quantize(Decimal("0.001")),
            "returned": returned.get(product.id, ZERO),
        })
    rows.sort(key=lambda r: (-r["units"], r["product"].name))
    return {"start": start, "end": end, "days": days, "rows": rows}


def valuation():
    """Stock on hand at batch cost, split by whether it can be sold."""
    today = clock.today()
    rows = {}
    batches = Batch.objects.filter(qty_remaining__gt=0).select_related("product__category")
    for batch in batches:
        row = rows.setdefault(batch.product.category.name, {"sellable": ZERO, "held": ZERO, "expired": ZERO})
        value = batch.qty_remaining * batch.unit_cost
        if batch.expiry_date and batch.expiry_date < today:
            row["expired"] += value
        elif batch.hold_status == Batch.QUARANTINED:
            row["held"] += value
        else:
            row["sellable"] += value
    result = [{"category": name, **values} for name, values in sorted(rows.items())]
    totals = {key: sum((r[key] for r in result), ZERO) for key in ("sellable", "held", "expired")}
    return {"rows": result, "totals": totals}


def wastage(start, end):
    records = (
        WastageRecord.objects.filter(business_date__range=(start, end))
        .annotate(loss=F("qty") * F("unit_cost"))
        .select_related("batch__product__unit", "recorded_by")
    )
    by_reason = {}
    for item in records:
        by_reason[item.reason_code] = by_reason.get(item.reason_code, ZERO) + item.loss
    return {
        "records": records,
        "by_reason": sorted(by_reason.items()),
        "expiry_loss": by_reason.get("EXPIRED", ZERO),
        "total": sum(by_reason.values(), ZERO),
    }


def stockouts(start, end):
    """Days each product ran out of sellable stock, most affected first."""
    counts = {}
    for row in stats.compute(start=start, end=end):
        if row.was_out_of_stock:
            counts.setdefault(row.product_id, []).append(row.date)
    products = Product.objects.in_bulk(counts)
    rows = [
        {"product": products[pid], "days": len(dates), "last": max(dates)} for pid, dates in counts.items()
    ]
    return sorted(rows, key=lambda r: (-r["days"], r["product"].name))


def expiring_value(days):
    batches = list(stock.expiring_batches(days))
    return {"batches": batches, "total": sum((b.value for b in batches), ZERO)}


def depleted_batches(limit=200):
    return (
        Batch.objects.filter(qty_remaining=0)
        .select_related("product", "supplier")
        .annotate(last_movement=Max("movements__occurred_at"))
        .order_by("-last_movement")[:limit]
    )


def purchase_history(start, end):
    """Goods received per supplier in the range, from posted deliveries. Opening stock
    is not a purchase, even when it names a supplier."""
    rows = (
        GoodsReceiptLine.objects.filter(
            receipt__status="POSTED", receipt__business_date__range=(start, end),
            receipt__supplier__isnull=False, receipt__kind__in=["PO", "DIRECT"],
        )
        .values("receipt__supplier_id", "receipt__supplier__name")
        .annotate(receipts=Count("receipt_id", distinct=True), value=Sum(F("qty") * F("unit_cost")))
        .order_by("receipt__supplier__name")
    )
    return list(rows)


def forecast_accuracy(days=28):
    """The latest forecast made before each day's sales against what sold, on in-stock days."""
    end = clock.today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    forecasts = Forecast.objects.filter(target_date__range=(start, end)).select_related("model_run")
    latest = {}
    for row in forecasts.order_by("generated_on", "id"):
        # A forecast generated on a day uses data up to the day before, so same-day is fair.
        if row.generated_on <= row.target_date:
            latest[(row.product_id, row.target_date)] = row
    if not latest:
        return {"start": start, "end": end, "rows": [], "wape": None, "bias": None, "compared": 0}
    actual = {
        (r.product_id, r.date): r
        for r in stats.compute(list({key[0] for key in latest}), start=start, end=end)
    }
    products = Product.objects.in_bulk({key[0] for key in latest})
    totals = {}
    for key, row in latest.items():
        observed = actual.get(key)
        if observed is None or observed.was_out_of_stock:
            continue
        item = totals.setdefault(key[0], {"actual": ZERO, "forecast": ZERO, "error": ZERO, "days": 0})
        item["actual"] += observed.units_sold
        item["forecast"] += row.quantity
        item["error"] += abs(observed.units_sold - row.quantity)
        item["days"] += 1
    rows = [{"product": products[pid], **item} for pid, item in sorted(totals.items())]
    sold = sum((r["actual"] for r in rows), ZERO)
    return {
        "start": start, "end": end, "rows": rows, "compared": sum(r["days"] for r in rows),
        "wape": float(sum((r["error"] for r in rows), ZERO) / sold) if sold else None,
        "bias": float(sum((r["forecast"] - r["actual"] for r in rows), ZERO) / sold) if sold else None,
    }


def dashboard():
    today = clock.today()
    summary = sales_summary(today, today)
    products = Product.objects.filter(status=Product.ACTIVE).select_related("unit")
    rows = stock.stock_rows(products)
    expiring = stock.expiring_batches(7)
    return {
        "today": today,
        "sales": summary[0] if summary else None,
        "active_products": len(rows),
        "out_of_stock": [r for r in rows if r["out_of_stock"]],
        "low_stock": [r for r in rows if r["low"] and not r["out_of_stock"]],
        "expired": expiring.filter(expiry_date__lt=today),
        "expiring": expiring.filter(expiry_date__gte=today),
        "open_alerts": ExpiryAlert.objects.filter(status=ExpiryAlert.OPEN).count(),
        "orders_to_approve": PurchaseOrder.objects.filter(status=PurchaseOrder.DRAFT).count(),
        "overdue_orders": procurement.overdue_orders(),
        "stock_value": valuation()["totals"],
    }


def velocity_change(days, product_ids=None):
    """Units sold per in-stock day in the last `days` complete days and the period before."""
    end = clock.today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    earlier = start - timedelta(days=days)
    products = Product.objects.select_related("unit").filter(status=Product.ACTIVE)
    if product_ids is not None:
        products = products.filter(id__in=product_ids)
    products = list(products)
    blank = {"units": ZERO, "stocked_units": ZERO, "days": 0}
    figures = {}
    for row in stats.compute([p.id for p in products], start=earlier, end=end):
        period = "current" if row.date >= start else "previous"
        item = figures.setdefault((row.product_id, period), dict(blank))
        item["units"] += row.units_sold
        if not row.was_out_of_stock:
            item["stocked_units"] += row.units_sold
            item["days"] += 1
    returned = dict(
        SaleReturnLine.objects.filter(sale_return__business_date__range=(start, end))
        .values_list("allocation__sale_line__product_id")
        .annotate(units=Sum("qty"))
        .order_by()
    )

    def per_day(item):
        if not item["days"]:
            return None
        return (item["stocked_units"] / item["days"]).quantize(Decimal("0.001"))

    rows = []
    for product in products:
        current = figures.get((product.id, "current"), blank)
        previous = figures.get((product.id, "previous"), blank)
        now, before = per_day(current), per_day(previous)
        change = None
        if now is not None and before:
            change = ((now - before) / before * 100).quantize(Decimal("0.1"))
        rows.append({
            "product": product, "current_units": current["units"], "current_in_stock_days": current["days"],
            "current_velocity": now, "current_returned_units": returned.get(product.id, ZERO),
            "previous_units": previous["units"], "previous_in_stock_days": previous["days"],
            "previous_velocity": before, "change_pct": change,
        })
    return {"from": start, "to": end, "previous_from": earlier, "rows": rows}

"""Stock value and how well stock performs, at batch cost.

Past stock is rebuilt from the append-only ledger. Stockout days come from the stored
daily statistics; the ledger is never replayed here.
"""

from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, DecimalField, ExpressionWrapper, F, Max, Min, Q, Sum
from django.db.models.functions import Round

from apps.analytics import calculations as calc
from apps.analytics import periods, sales
from apps.catalog.models import Product
from apps.core import clock
from apps.core.errors import ServiceError
from apps.core.values import money
from apps.forecasting.models import DailyProductStat
from apps.inventory import queries as stock
from apps.inventory.models import Batch, StockMovement, WastageRecord
from apps.sales.models import SaleLine

ZERO = Decimal("0")
COVER_DAYS = 28
VALUE_GROUPS = ["none", "category", "product"]
PERFORMANCE_GROUPS = ["product", "category"]
PERFORMANCE_SORTS = [
    "days_since_sale", "stock_value", "days_of_cover", "turns", "stockout_days", "loss_value",
]


def _exact(quantity, cost):
    return ExpressionWrapper(F(quantity) * F(cost), output_field=DecimalField(max_digits=20, decimal_places=7))


def first_movement_date():
    return StockMovement.objects.aggregate(first=Min("business_date"))["first"]


def _batches_on(on_date, product_ids=None):
    """One dictionary per batch that held stock at the end of `on_date`."""
    if on_date == clock.today():
        rows = Batch.objects.filter(qty_remaining__gt=0)
        if product_ids is not None:
            rows = rows.filter(product_id__in=product_ids)
        return [
            {"batch": b.id, "product": b.product_id, "expiry": b.expiry_date, "cost": b.unit_cost,
             "quantity": b.qty_remaining, "held": b.hold_status == Batch.QUARANTINED}
            for b in rows
        ]
    rows = StockMovement.objects.filter(business_date__lte=on_date)
    if product_ids is not None:
        rows = rows.filter(product_id__in=product_ids)
    rows = (
        rows.values("batch_id", "product_id", "batch__expiry_date", "batch__unit_cost")
        .annotate(total=Sum("quantity"))
        .filter(total__gt=0)
        .order_by()
    )
    return [
        {"batch": r["batch_id"], "product": r["product_id"], "expiry": r["batch__expiry_date"],
         "cost": r["batch__unit_cost"], "quantity": r["total"], "held": False}
        for r in rows
    ]


def value(on_date, group="category"):
    if group not in VALUE_GROUPS:
        raise ServiceError("Unknown grouping.", details={"field": "group_by", "allowed": VALUE_GROUPS})
    today = clock.today()
    if on_date > today:
        raise ServiceError("Stock value cannot be given for a future date.", details={"field": "on_date"})
    first = first_movement_date()
    recorded = first is not None and on_date >= first
    parts = ["sellable_value", "held_value", "expired_value"] if on_date == today else [
        "unexpired_value", "expired_value"
    ]
    batches = _batches_on(on_date) if recorded else []
    products = Product.objects.select_related("category", "unit").in_bulk({b["product"] for b in batches})
    estimated, opening = sales.cost_origins()
    totals = dict.fromkeys(["stock_value", *parts], ZERO)
    rows, estimated_value, opening_value, zero_cost = {}, ZERO, ZERO, 0
    for batch in batches:
        product = products[batch["product"]]
        amount = money(batch["quantity"] * batch["cost"])
        if batch["expiry"] is not None and batch["expiry"] < on_date:
            part = "expired_value"
        elif on_date != today:
            part = "unexpired_value"
        else:
            part = "held_value" if batch["held"] else "sellable_value"
        estimated_value += amount if batch["batch"] in estimated else ZERO
        opening_value += amount if batch["batch"] in opening else ZERO
        zero_cost += 1 if batch["cost"] == 0 else 0
        totals["stock_value"] += amount
        totals[part] += amount
        if group == "none":
            continue
        if group == "product":
            key = product.id
            names = {"product_id": product.id, "name": product.name, "sku": product.sku,
                     "category": product.category.name, "unit": product.unit.name, "quantity": ZERO}
        else:
            key = product.category_id
            names = {"category_id": product.category_id, "name": product.category.name}
        row = rows.setdefault(key, {**names, **dict.fromkeys(["stock_value", *parts], ZERO)})
        if group == "product":
            row["quantity"] += batch["quantity"]
        row["stock_value"] += amount
        row[part] += amount
    items = sorted(rows.values(), key=lambda row: row["name"])
    for row in items:
        row["share_pct"] = calc.share(row["stock_value"], totals["stock_value"])

    notes = [
        "Stock is valued at the cost recorded on each batch, which the store owner has confirmed "
        "excludes purchase tax."
    ]
    if on_date != today:
        notes.append("For a past date, quarantined stock is not separated from other unexpired stock.")
    if opening_value:
        notes.append(f"{calc.text(opening_value, 'money')} of this value uses costs entered with opening stock.")
    estimates = []
    if estimated_value:
        estimates.append(
            f"{calc.text(estimated_value, 'money')} of this value is stock found at a stocktake, priced at "
            "the product's default cost."
        )
    if zero_cost:
        estimates.append(f"{zero_cost} batch(es) have no cost recorded and count as zero.")
    return {
        "coverage": periods.COMPLETE if recorded else periods.NOT_RECORDED, "first_recorded": first,
        "on_date": on_date,
        "totals": {name: {"value": amount if recorded else None} for name, amount in totals.items()},
        "items": calc.ranked(items, "stock_value", True), "notes": notes, "estimates": estimates,
    }


def _by_product(rows, field):
    return {row["product_id"]: row[field] for row in rows}


def _average_stock_value(period, product_ids):
    """{product_id: average of the daily closing stock value over the period}."""
    movements = StockMovement.objects.filter(product_id__in=product_ids)
    amount = _exact("quantity", "unit_cost")
    opening = _by_product(
        movements.filter(business_date__lt=period.start).values("product_id").annotate(total=Sum(amount))
        .order_by(), "total"
    )
    totals = {key: value * period.days for key, value in opening.items()}
    changes = (
        movements.filter(business_date__range=(period.start, period.end))
        .values("product_id", "business_date").annotate(total=Sum(amount)).order_by()
    )
    for row in changes:
        # A change counts in the closing value of its day and of every later day.
        remaining = (period.end - row["business_date"]).days + 1
        totals[row["product_id"]] = totals.get(row["product_id"], ZERO) + row["total"] * remaining
    return {key: total / period.days for key, total in totals.items()}


def _daily_stats(period, product_ids):
    """Stockout days in the period, and units per in-stock day over the last 28 days,
    from the stored daily statistics."""
    last = DailyProductStat.objects.aggregate(last=Max("date"))["last"]
    rows = DailyProductStat.objects.filter(product_id__in=product_ids)
    covered = last is not None and last >= period.start
    stockouts = {}
    if covered:
        counted = (
            rows.filter(date__range=(period.start, period.end)).values("product_id")
            .annotate(days=Count("id", filter=Q(was_out_of_stock=True))).order_by()
        )
        stockouts = _by_product(counted, "days")
    end = clock.today() - timedelta(days=1)
    recent = (
        rows.filter(date__range=(end - timedelta(days=COVER_DAYS - 1), end), was_out_of_stock=False)
        .values("product_id").annotate(units=Sum("units_sold"), days=Count("id")).order_by()
    )
    speed = {row["product_id"]: row["units"] / row["days"] for row in recent}
    return last, covered, stockouts, speed


def performance(period, group="product", product_ids=None, category_ids=None, min_days_without_sale=None,
                sort_by="stock_value", descending=True):
    if group not in PERFORMANCE_GROUPS:
        raise ServiceError("Unknown grouping.", details={"field": "group_by", "allowed": PERFORMANCE_GROUPS})
    if sort_by not in PERFORMANCE_SORTS:
        raise ServiceError("Unknown sort order.", details={"field": "sort_by", "allowed": PERFORMANCE_SORTS})
    if group == "category" and (sort_by == "days_of_cover" or min_days_without_sale is not None):
        raise ServiceError(
            "Days of cover and days without a sale are figures of single products.",
            details={"field": "group_by"},
        )
    today = clock.today()
    first = first_movement_date()
    coverage = periods.coverage(period, first)
    chosen = Product.objects.select_related("category", "unit")
    if product_ids is not None:
        chosen = chosen.filter(id__in=product_ids)
    if category_ids is not None:
        chosen = chosen.filter(category_id__in=category_ids)
    products = {p.id: p for p in chosen}
    ids = list(products)
    estimated, opening = sales.cost_origins()

    on_hand = {}
    for batch in _batches_on(today, ids):
        on_hand[batch["product"]] = on_hand.get(batch["product"], ZERO) + money(batch["quantity"] * batch["cost"])
    sellable = stock.available_by_product(ids)
    last_sold = _by_product(
        SaleLine.objects.filter(product_id__in=ids, sale__status="COMPLETED").values("product_id")
        .annotate(day=Max("sale__business_date")).order_by(), "day"
    )
    first_stocked = _by_product(
        StockMovement.objects.filter(product_id__in=ids).values("product_id")
        .annotate(day=Min("business_date")).order_by(), "day"
    )
    sold = sales.aggregate(period, "product", ids, None, origins=(estimated, opening))
    average = _average_stock_value(period, ids)
    last_stat, covered, stockouts, speed = _daily_stats(period, ids)
    rounded = Round(_exact("qty", "unit_cost"), 2)
    losses = _by_product(
        WastageRecord.objects.filter(batch__product_id__in=ids, business_date__range=(period.start, period.end))
        .values(product_id=F("batch__product_id")).annotate(total=Sum(rounded)).order_by(), "total"
    )
    adjustments = _by_product(
        StockMovement.objects.filter(
            product_id__in=ids, movement_type="ADJUSTMENT", business_date__range=(period.start, period.end)
        ).values("product_id").annotate(total=Sum(Round(_exact("quantity", "unit_cost"), 2))).order_by(), "total"
    )

    rows = []
    idle = 0
    for product_id, product in products.items():
        figures = sold.get(product_id)
        stock_value = on_hand.get(product_id, ZERO)
        active = product.status == Product.ACTIVE
        if not (active or stock_value or figures or product_id in losses or product_id in adjustments):
            continue
        last = last_sold.get(product_id)
        stocked = first_stocked.get(product_id)
        # Never sold: counted from the first day it had stock.
        since = last or stocked
        quantity = sellable.get(product_id, ZERO)
        per_day = speed.get(product_id)
        if quantity > 0 and per_day == 0:
            idle += 1
        cogs = sales.derived(figures)["cogs"] if figures else ZERO
        rows.append({
            "product_id": product_id, "name": product.name, "sku": product.sku,
            "category_id": product.category_id, "category": product.category.name, "unit": product.unit.name,
            "sellable_qty": quantity, "stock_value": stock_value,
            "units": figures["units"] if figures else ZERO, "cogs": cogs,
            "average_stock_value": average.get(product_id, ZERO),
            "turns": calc.ratio(cogs, average.get(product_id, ZERO)),
            "last_sale_date": last, "days_since_sale": (today - since).days if since else None,
            "new_product": bool(
                min_days_without_sale is not None and stocked and (today - stocked).days < min_days_without_sale
            ),
            "days_of_cover": calc.ratio(quantity, per_day, "0.1") if per_day else None,
            "stockout_days": stockouts.get(product_id, 0) if covered else None,
            "loss_value": losses.get(product_id, ZERO),
            "adjustment_value": adjustments.get(product_id, ZERO),
        })

    if min_days_without_sale is not None:
        cutoff = today - timedelta(days=min_days_without_sale)
        # "Not sold in N days" means no sale after the cut-off day, with stock still held.
        rows = [
            row for row in rows
            if row["stock_value"] > 0 or row["sellable_qty"] > 0
            if row["last_sale_date"] is None or row["last_sale_date"] <= cutoff
        ]
    totals = {
        "stock_value": sum((r["stock_value"] for r in rows), ZERO),
        "cogs": sum((r["cogs"] for r in rows), ZERO),
        "loss_value": sum((r["loss_value"] for r in rows), ZERO),
        "adjustment_value": sum((r["adjustment_value"] for r in rows), ZERO),
    }
    totals["turns"] = calc.ratio(totals["cogs"], sum((r["average_stock_value"] for r in rows), ZERO))
    if group == "category":
        rows = _by_category(rows, covered)
    else:
        for row in rows:
            del row["category_id"], row["average_stock_value"]
            if min_days_without_sale is None:
                del row["new_product"]
    rows.sort(key=lambda row: row["name"])

    notes = [
        "Stock quantities and values are as of now. Sales, turns, losses and stockout days are for the period.",
        "Losses (wastage and expiry) and stock adjustments are shown apart from cost of goods sold.",
    ]
    if last_stat is None:
        notes.append(
            "Stockout days and days of cover are not available: daily statistics have not been built "
            "(command build_daily_stats)."
        )
    else:
        if not covered:
            notes.append(f"Stockout days are not available: daily statistics stop on {last_stat}, before this period.")
        if last_stat < min(period.end, today - timedelta(days=1)):
            notes.append(f"Daily statistics stop on {last_stat}; later days are missing from stockouts and cover.")
    if idle:
        notes.append(
            f"{idle} product(s) have stock but sold nothing on any in-stock day in the last {COVER_DAYS} days, "
            "so days of cover is not defined for them."
        )
    estimates = []
    if any(sold[key]["estimated_cost"] for key in sold):
        estimates.append("Some cost of goods sold comes from stock priced at a default cost.")
    if any(sold[key]["zero_cost_units"] for key in sold):
        estimates.append("Some units sold have no cost recorded.")
    amounts = {name: {"value": amount} for name, amount in totals.items()}
    if coverage == periods.NOT_RECORDED:
        for name in ("cogs", "loss_value", "adjustment_value", "turns"):
            amounts[name]["value"] = None
    return {
        "coverage": coverage, "first_recorded": first, "totals": amounts,
        "items": calc.ranked(rows, sort_by, descending), "notes": notes, "estimates": estimates,
    }


def _by_category(rows, covered):
    """Adds products up. Quantities have different units, so only money and days are added."""
    found = {}
    for row in rows:
        target = found.setdefault(row["category_id"], {
            "category_id": row["category_id"], "name": row["category"], "products": 0,
            "stock_value": ZERO, "cogs": ZERO, "average_stock_value": ZERO, "turns": None,
            "days_since_sale": None, "stockout_days": 0 if covered else None,
            "loss_value": ZERO, "adjustment_value": ZERO,
        })
        target["products"] += 1
        for name in ("stock_value", "cogs", "average_stock_value", "loss_value", "adjustment_value"):
            target[name] += row[name]
        if covered:
            target["stockout_days"] += row["stockout_days"]
        since = [d for d in (target["days_since_sale"], row["days_since_sale"]) if d is not None]
        target["days_since_sale"] = min(since, default=None)
    for target in found.values():
        target["turns"] = calc.ratio(target["cogs"], target.pop("average_stock_value"))
    return list(found.values())

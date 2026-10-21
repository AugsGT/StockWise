"""Sales and profit figures from completed sales and returns.

A sale counts on its business date and a return on the day of the return. Costs are
the batch costs recorded when the goods were sold, never today's catalogue cost.
"""

from datetime import timedelta
from decimal import Decimal

from django.db import connection
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Min, Q, Sum
from django.db.models.functions import ExtractHour, ExtractIsoWeekDay, Round, TruncMonth, TruncWeek
from django.utils import timezone

from apps.analytics import calculations as calc
from apps.analytics import periods
from apps.catalog.models import Category, Product
from apps.core import clock
from apps.core.errors import ServiceError
from apps.core.values import money
from apps.forecasting.models import DailyProductStat
from apps.inventory.models import StockMovement
from apps.sales.models import Sale, SaleAllocation, SaleLine, SaleReturnLine

ZERO = Decimal("0")
ENTITY_GROUPS = ["product", "category"]
TIME_GROUPS = ["day", "week", "month"]
CYCLE_GROUPS = ["weekday", "hour"]
GROUPS = ["none", *ENTITY_GROUPS, *TIME_GROUPS, *CYCLE_GROUPS]
SORTS = [
    "net_revenue", "sales_value", "units", "gross_profit", "margin_pct", "transactions", "change", "change_pct",
]
MAX_SERIES_ROWS = 100
MAX_HOUR_DAYS = 366
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# Figures that can be added together. Everything else is worked out from these.
ADDITIVE = [
    "sales_value", "sales_tax", "discounts", "units", "transactions", "cogs_sales", "estimated_cost",
    "opening_cost", "zero_cost_units", "refunds", "refund_tax", "returned_units", "returned_cost",
]
TOTALS = [
    "sales_value", "refunds", "net_sales", "net_revenue", "cogs", "gross_profit", "margin_pct",
    "discounts", "transactions", "avg_transaction_value", "units", "returned_units",
]
COMPARED = ["net_revenue", "units", "gross_profit", "margin_pct"]

TAX_NOTE = (
    "Costs are used as entered at receiving, which the store owner has confirmed exclude "
    "purchase tax. Gross profit and margin do not allow for purchase tax."
)


def first_sale_date():
    return Sale.objects.filter(status=Sale.COMPLETED).aggregate(first=Min("business_date"))["first"]


def cost_origins():
    """Batch ids whose cost is an estimate (found at a stocktake) or was entered as opening
    stock. A quarantine batch split off by a return takes the origin of its parent."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH RECURSIVE origin (id, kind) AS (
                SELECT b.id, CASE WHEN b.receipt_line_id IS NULL THEN 'ESTIMATED' ELSE r.kind END
                  FROM inventory_batch b
                  LEFT JOIN goods_receipt_line l ON l.id = b.receipt_line_id
                  LEFT JOIN goods_receipt r ON r.id = l.receipt_id
                 WHERE b.parent_batch_id IS NULL
                UNION ALL
                SELECT child.id, origin.kind
                  FROM inventory_batch child JOIN origin ON child.parent_batch_id = origin.id
            )
            SELECT id, kind FROM origin WHERE kind IN ('ESTIMATED', 'OPENING')
            """
        )
        rows = cursor.fetchall()
    return (
        {batch_id for batch_id, kind in rows if kind == "ESTIMATED"},
        {batch_id for batch_id, kind in rows if kind == "OPENING"},
    )


def _filters(prefix, product_ids, category_ids):
    found = {}
    if product_ids is not None:
        found[f"{prefix}product_id__in"] = product_ids
    if category_ids is not None:
        found[f"{prefix}product__category_id__in"] = category_ids
    return found


def _group_expression(group, prefix):
    """The database expression for a sale line's group. `prefix` leads to the sale line."""
    return {
        "product": F(f"{prefix}product_id"),
        "category": F(f"{prefix}product__category_id"),
        "day": F(f"{prefix}sale__business_date"),
        "week": TruncWeek(f"{prefix}sale__business_date"),
        "month": TruncMonth(f"{prefix}sale__business_date"),
        "weekday": ExtractIsoWeekDay(f"{prefix}sale__business_date"),
        "hour": ExtractHour(f"{prefix}sale__sold_at"),
    }[group]


def _return_key(group, line):
    day = line["sale_return__business_date"]
    if group == "none":
        return None
    if group == "product":
        return line["allocation__sale_line__product_id"]
    if group == "category":
        return line["allocation__sale_line__product__category_id"]
    if group == "day":
        return day
    if group == "week":
        return day - timedelta(days=day.weekday())
    if group == "month":
        return day.replace(day=1)
    if group == "weekday":
        return day.isoweekday()
    return timezone.localtime(line["sale_return__returned_at"]).hour


def _grouped(queryset, group, prefix, by_week, **totals):
    """[(key, figures)] for a queryset of sale lines or their allocations."""
    names = {}
    if group != "none":
        names["group_key"] = _group_expression(group, prefix)
    if by_week:
        names["week_key"] = _group_expression("week", prefix)
    if not names:
        rows = [queryset.aggregate(**totals)]
    else:
        rows = queryset.values(**names).annotate(**totals).order_by()
    result = []
    for row in rows:
        key = row.get("group_key")
        result.append(((key, row["week_key"]) if by_week else key, row))
    return result


def aggregate(period, group="none", product_ids=None, category_ids=None, by_week=False, origins=None):
    """{key: additive figures}. With `by_week` the key is (group key, Monday)."""
    estimated, opening = origins if origins is not None else (set(), set())
    figures = {}

    def add(key, values):
        target = figures.setdefault(key, dict.fromkeys(ADDITIVE, ZERO))
        for name, value in values.items():
            if name in target and value:
                target[name] += value

    window = (period.start, period.end)
    lines = SaleLine.objects.filter(
        sale__status=Sale.COMPLETED, sale__business_date__range=window,
        **_filters("", product_ids, category_ids),
    )
    for key, row in _grouped(
        lines, group, "", by_week,
        sales_value=Sum("line_total"), sales_tax=Sum("tax_amount"), discounts=Sum("discount"),
        units=Sum("qty"), transactions=Count("sale_id", distinct=True),
    ):
        add(key, row)

    allocations = SaleAllocation.objects.filter(
        sale_line__sale__status=Sale.COMPLETED, sale_line__sale__business_date__range=window,
        **_filters("sale_line__", product_ids, category_ids),
    )
    # Each batch's cost is rounded to cents, so that rows add up to the total.
    cost = Round(
        ExpressionWrapper(F("qty") * F("unit_cost"), output_field=DecimalField(max_digits=20, decimal_places=7)),
        2,
    )
    for key, row in _grouped(
        allocations, group, "sale_line__", by_week,
        cogs_sales=Sum(cost), estimated_cost=Sum(cost, filter=Q(batch_id__in=estimated)),
        opening_cost=Sum(cost, filter=Q(batch_id__in=opening)),
        zero_cost_units=Sum("qty", filter=Q(unit_cost=0)),
    ):
        add(key, row)

    for key, week, values in _returns(period, group, product_ids, category_ids, estimated, opening):
        add((key, week) if by_week else key, values)

    if group == "none" and not by_week:
        figures.setdefault(None, dict.fromkeys(ADDITIVE, ZERO))
    return figures


def _returns(period, group, product_ids, category_ids, estimated, opening):
    """Yields (group key, Monday, figures) for each return line dated in the period.

    Refunded tax and returned cost are worked out cumulatively, so a line that is
    returned in full reverses its tax and cost exactly.
    """
    wanted = SaleReturnLine.objects.filter(
        sale_return__business_date__range=(period.start, period.end),
        **_filters("allocation__sale_line__", product_ids, category_ids),
    )
    history = SaleReturnLine.objects.filter(
        allocation__sale_line_id__in=wanted.values("allocation__sale_line_id")
    ).order_by("id").values(
        "qty", "refund_amount", "allocation_id", "allocation__unit_cost", "allocation__batch_id",
        "allocation__sale_line_id", "allocation__sale_line__tax_amount", "allocation__sale_line__line_total",
        "allocation__sale_line__product_id", "allocation__sale_line__product__category_id",
        "sale_return__business_date", "sale_return__returned_at",
    )
    refunded, returned = {}, {}
    for line in history:
        sale_line, allocation = line["allocation__sale_line_id"], line["allocation_id"]
        tax, total = line["allocation__sale_line__tax_amount"], line["allocation__sale_line__line_total"]
        money_before = refunded.get(sale_line, ZERO)
        money_after = money_before + line["refund_amount"]
        refunded[sale_line] = money_after
        units_before = returned.get(allocation, ZERO)
        units_after = units_before + line["qty"]
        returned[allocation] = units_after
        day = line["sale_return__business_date"]
        if not period.start <= day <= period.end:
            continue
        unit_cost = line["allocation__unit_cost"]
        cost = money(units_after * unit_cost) - money(units_before * unit_cost)
        batch = line["allocation__batch_id"]
        yield _return_key(group, line), day - timedelta(days=day.weekday()), {
            "refunds": line["refund_amount"],
            "refund_tax": calc.tax_share(tax, total, money_after) - calc.tax_share(tax, total, money_before),
            "returned_units": line["qty"],
            "returned_cost": cost,
            "estimated_cost": -cost if batch in estimated else ZERO,
            "opening_cost": -cost if batch in opening else ZERO,
        }


def derived(figures):
    """The reported figures for one group."""
    net_revenue = (figures["sales_value"] - figures["sales_tax"]) - (figures["refunds"] - figures["refund_tax"])
    cogs = figures["cogs_sales"] - figures["returned_cost"]
    gross_profit = net_revenue - cogs
    return {
        **{name: figures[name] for name in
           ("sales_value", "refunds", "discounts", "units", "returned_units")},
        "transactions": int(figures["transactions"]),
        "net_sales": figures["sales_value"] - figures["refunds"],
        "net_revenue": net_revenue,
        "cogs": cogs,
        "gross_profit": gross_profit,
        "margin_pct": calc.share(gross_profit, net_revenue),
        "avg_transaction_value": calc.ratio(figures["sales_value"], figures["transactions"]),
    }


def _totals(period, comparing, coverage, product_ids, category_ids, origins):
    current = aggregate(period, "none", product_ids, category_ids, origins=origins)[None]
    now = derived(current)
    if comparing is None:
        recorded = coverage != periods.NOT_RECORDED
        return {name: {"value": now[name] if recorded else None} for name in TOTALS}, current
    earlier, earlier_coverage = comparing
    before = derived(aggregate(earlier, "none", product_ids, category_ids, origins=origins)[None])
    return {
        name: calc.change(now[name], before[name], coverage, earlier_coverage, name == "margin_pct")
        for name in TOTALS
    }, current


def _buckets(group, start, end):
    """The days, weeks or months of a range, oldest first."""
    found, day = [], start
    while day <= end:
        if group == "day":
            key = day
        elif group == "week":
            key = day - timedelta(days=day.weekday())
        else:
            key = day.replace(day=1)
        if not found or found[-1] != key:
            found.append(key)
        day += timedelta(days=1)
    return found


def _describe(group, keys):
    """{key: the columns that name the row}."""
    if group == "product":
        products = Product.objects.select_related("category", "unit").in_bulk(keys)
        return {
            key: {"product_id": key, "name": p.name, "sku": p.sku, "category": p.category.name, "unit": p.unit.name}
            for key, p in products.items()
        }
    if group == "category":
        return {
            key: {"category_id": key, "name": c.name} for key, c in Category.objects.in_bulk(keys).items()
        }
    if group == "weekday":
        return {key: {"weekday": WEEKDAYS[key - 1]} for key in keys}
    if group == "hour":
        return {key: {"hour": f"{key:02d}:00"} for key in keys}
    column = {"day": "date", "week": "week_start", "month": "month_start"}[group]
    return {key: {column: key} for key in keys}


def _complete_weeks(period, first):
    """The span of whole Monday-to-Sunday weeks inside the period and recorded history,
    leaving out today. Returns a Period or None."""
    start = max(period.start, first)
    end = min(period.end, clock.today() - timedelta(days=1))
    monday = start + timedelta(days=(7 - start.weekday()) % 7)
    sunday = end - timedelta(days=(end.weekday() + 1) % 7)
    if sunday < monday:
        return None
    return periods.Period(monday, sunday, "custom", True)


def _trends(period, first, group, product_ids, category_ids, keys):
    """{key: trend of weekly net revenue}; the key None is the selected total."""
    span = _complete_weeks(period, first) if first else None
    if span is None:
        return {key: calc.trend([]) for key in [None, *keys]}
    mondays = _buckets("week", span.start, span.end)
    total = aggregate(span, "none", product_ids, category_ids, by_week=True)
    rows = aggregate(span, group, product_ids, category_ids, by_week=True) if keys else {}

    def series(figures, key):
        blank = dict.fromkeys(ADDITIVE, ZERO)
        return [derived(figures.get((key, monday), blank))["net_revenue"] for monday in mondays]

    return {None: calc.trend(series(total, None)), **{key: calc.trend(series(rows, key)) for key in keys}}


def _unusual(group, first, product_ids, category_ids):
    """{key: columns} comparing the last 7 complete days with the 8 weeks before them."""
    end = clock.today() - timedelta(days=1)
    start = end - timedelta(days=7 * (calc.TREND_WEEKS + 1) - 1)
    if first is None or first > start:
        return None
    column = "product_id" if group == "product" else "product__category_id"
    rows = (
        SaleLine.objects.filter(
            sale__status=Sale.COMPLETED, sale__business_date__range=(start, end),
            **_filters("", product_ids, category_ids),
        )
        .values_list(column, "sale__business_date")
        .annotate(units=Sum("qty"))
        .order_by()
    )
    weeks = {}
    for key, day, units in rows:
        totals = weeks.setdefault(key, [ZERO] * (calc.TREND_WEEKS + 1))
        totals[(end - day).days // 7] += units
    stockouts = {}
    if group == "product":
        # A product first stocked inside the window would look unusually high.
        known = set(
            StockMovement.objects.filter(product_id__in=list(weeks), business_date__lte=start)
            .values_list("product_id", flat=True)
        )
        weeks = {key: totals for key, totals in weeks.items() if key in known}
        recent = DailyProductStat.objects.filter(
            product_id__in=list(weeks), date__gt=end - timedelta(days=7), date__lte=end, was_out_of_stock=True
        ).values_list("product_id").annotate(days=Count("id")).order_by()
        stockouts = dict(recent)
    result = {}
    for key, totals in weeks.items():
        latest, earlier = totals[0], totals[1:]
        ordered = sorted(earlier)
        result[key] = {
            "unusual": calc.unusual(latest, earlier),
            "last_7_days_units": latest,
            "typical_week_units": (ordered[3] + ordered[4]) / 2,
        }
        if group == "product":
            result[key]["recent_stockout_days"] = stockouts.get(key, 0)
    return result


def _check(period, earlier, group, sort_by, include_trend, flag_unusual, min_net_revenue):
    if group not in GROUPS:
        raise ServiceError("Unknown grouping.", details={"field": "group_by", "allowed": GROUPS})
    if sort_by is not None:
        if sort_by not in SORTS:
            raise ServiceError("Unknown sort order.", details={"field": "sort_by", "allowed": SORTS})
        if group == "none":
            raise ServiceError("A total has nothing to sort.", details={"field": "sort_by"})
        if sort_by in ("change", "change_pct") and (earlier is None or group in TIME_GROUPS):
            raise ServiceError(
                "Sorting by change needs a comparison, grouped by product, category, weekday or hour.",
                details={"field": "sort_by"},
            )
    if flag_unusual and group not in ENTITY_GROUPS:
        raise ServiceError("Unusual changes need grouping by product or category.", details={"field": "flag_unusual"})
    if min_net_revenue is not None and group not in ENTITY_GROUPS:
        raise ServiceError(
            "A minimum revenue needs grouping by product or category.", details={"field": "min_net_revenue"}
        )
    if group == "hour" and period.days > MAX_HOUR_DAYS:
        raise ServiceError(f"Grouping by hour covers at most {MAX_HOUR_DAYS} days.", details={"field": "period"})


def report(period, earlier=None, group="none", product_ids=None, category_ids=None, sort_by=None,
           descending=True, min_net_revenue=None, include_trend=False, flag_unusual=False):
    """Totals and rows for a period, with an optional comparison. Rows are not cut short."""
    _check(period, earlier, group, sort_by, include_trend, flag_unusual, min_net_revenue)
    first = first_sale_date()
    coverage = periods.coverage(period, first)
    comparing = None if earlier is None else (earlier, periods.coverage(earlier, first))
    origins = cost_origins()
    totals, figures = _totals(period, comparing, coverage, product_ids, category_ids, origins)
    result = {"coverage": coverage, "totals": totals, "items": [], "series": False, "trend": None}
    notes = [TAX_NOTE]
    estimates = []
    if figures["estimated_cost"]:
        share = calc.share(figures["estimated_cost"], figures["cogs_sales"] - figures["returned_cost"])
        estimates.append(
            f"{calc.text(figures['estimated_cost'], 'money')} of cost of goods sold"
            f"{f' ({share}%)' if share is not None else ''} comes from stock found at a stocktake and "
            "priced at the product's default cost."
        )
    if figures["zero_cost_units"]:
        estimates.append(
            f"{calc.text(figures['zero_cost_units'], 'quantity')} units were sold from batches with no cost "
            "recorded, so their profit is overstated."
        )
    if figures["opening_cost"]:
        notes.append(
            f"{calc.text(figures['opening_cost'], 'money')} of cost of goods sold uses costs entered "
            "with opening stock."
        )
    modes = list(
        Sale.objects.filter(status=Sale.COMPLETED, business_date__range=(period.start, period.end))
        .values_list("prices_include_tax", flat=True).distinct().order_by()
    )
    if len(modes) == 1:
        notes.append(f"Discounts are entered {'including' if modes[0] else 'excluding'} tax.")
    elif modes:
        notes.append("The tax setting changed in this period: discounts mix amounts with and without tax.")

    if group != "none" and coverage != periods.NOT_RECORDED:
        _rows(result, notes, period, comparing, group, product_ids, category_ids, origins, first,
              sort_by, descending, min_net_revenue, include_trend, flag_unusual)
    if include_trend:
        if result["trend"] is None:
            result["trend"] = _trends(period, first, group, product_ids, category_ids, [])[None]
        notes.append(
            "A trend uses complete weeks of net revenue (Mann-Kendall test, p below 0.05). Holidays and "
            "seasons are not removed, and when many items are checked some will pass by chance."
        )
    result.update(notes=notes, estimates=estimates, first_recorded=first)
    return result


def _rows(result, notes, period, comparing, group, product_ids, category_ids, origins, first,
          sort_by, descending, min_net_revenue, include_trend, flag_unusual):
    current = aggregate(period, group, product_ids, category_ids, origins=origins)
    comparable = comparing is not None and group not in TIME_GROUPS
    previous = {}
    if comparable and comparing[1] != periods.NOT_RECORDED:
        previous = aggregate(comparing[0], group, product_ids, category_ids, origins=origins)
    if comparing is not None and not comparable:
        notes.append("The comparison applies to the totals, not to each day, week or month.")

    unusual = None
    if flag_unusual:
        unusual = _unusual(group, first, product_ids, category_ids)
        if unusual is None:
            notes.append("Unusual changes need 9 complete weeks of sales history, which are not recorded yet.")

    recorded_start = max(period.start, first)
    if group in TIME_GROUPS:
        keys = _buckets(group, recorded_start, period.end)
        result["series"] = sort_by is None
        if result["series"] and len(keys) > MAX_SERIES_ROWS:
            raise ServiceError(
                f"That is more than {MAX_SERIES_ROWS} rows. Group by week or month, or choose a shorter period.",
                details={"field": "group_by"},
            )
        if group != "day":
            notes.append("The first and last week or month may be only partly inside the period.")
    elif group == "weekday":
        keys = list(range(1, 8))
        result["series"] = sort_by is None
    elif group == "hour":
        keys = sorted(set(current) | set(previous))
        result["series"] = sort_by is None
    else:
        flagged = {key for key, row in (unusual or {}).items() if row["unusual"] != "usual"}
        keys = list(set(current) | set(previous) | flagged)

    trends = None
    if include_trend:
        trends = _trends(period, first, group, product_ids, category_ids,
                         keys if group in ENTITY_GROUPS else [])
        result["trend"] = trends[None]

    names = _describe(group, keys)
    total_revenue = result["totals"]["net_revenue"]["value"]
    total_profit = result["totals"]["gross_profit"]["value"]
    weekdays = [day.isoweekday() for day in _buckets("day", recorded_start, period.end)] if group == "weekday" else []
    blank = dict.fromkeys(ADDITIVE, ZERO)
    rows = []
    for key in keys:
        now = derived(current.get(key, blank))
        row = {**names[key], **now}
        if group in ENTITY_GROUPS:
            row.pop("avg_transaction_value")
            row["share_pct"] = calc.share(now["net_revenue"], total_revenue)
            row["profit_share_pct"] = calc.share(now["gross_profit"], total_profit)
        if group == "weekday":
            row["days"] = weekdays.count(key)
            row["avg_sales_per_day"] = calc.ratio(now["sales_value"], row["days"])
        if comparable:
            before = derived(previous.get(key, blank))
            changed = calc.change(
                now["net_revenue"], before["net_revenue"], result["coverage"], comparing[1]
            )
            if comparing[1] != periods.NOT_RECORDED:
                row.update({f"previous_{name}": before[name] for name in COMPARED})
                row["units_change"] = now["units"] - before["units"]
            row.update(change=changed["change"], change_pct=changed["change_pct"],
                       change_note=changed["change_note"])
        if trends is not None and group in ENTITY_GROUPS:
            row["trend"] = trends[key]["verdict"]
        if unusual is not None:
            row.update(unusual.get(key, {"unusual": None}))
        rows.append(row)

    if min_net_revenue is not None:
        rows = [row for row in rows if row["net_revenue"] >= min_net_revenue]
    if group in ENTITY_GROUPS or sort_by is not None:
        rows.sort(key=lambda row: str(row.get("name", "")))
        rows = calc.ranked(rows, sort_by or "net_revenue", descending)
    if unusual is not None and sort_by is None:
        rows.sort(key=lambda row: row["unusual"] in (None, "usual"))
    result["items"] = rows

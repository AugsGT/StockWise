"""Entry points of business analytics, used by the assistant tools and the pages.

Each checks permission and parameters, reads inside a read-only transaction with a time
limit, and returns one JSON-ready shape. Figures are calculated here and in the
modules beside it, never by a language model.
"""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import psycopg
from django.conf import settings
from django.db import OperationalError, connection, transaction

from apps.accounts.roles import require
from apps.analytics import baskets, inventory, periods, procurement, sales
from apps.analytics import calculations as calc
from apps.catalog.models import Category, Product
from apps.core import clock, values
from apps.core.errors import ServiceError
from apps.forecasting import stats
from apps.suppliers.models import Supplier

TIMEOUT_MS = 5000
MAX_LIMIT = 100
MAX_PRODUCTS = 100

SALES_PERMISSIONS = ("reports.view", "sales.view")
STOCK_PERMISSIONS = ("reports.view", "stock.view")
PROCUREMENT_PERMISSIONS = ("reports.view", "po.view", "suppliers.view")

# column: (label, unit). A "previous_" column uses the same unit.
FIELDS = {
    "name": ("Name", "text"), "sku": ("SKU", "text"), "category": ("Category", "text"),
    "unit": ("Unit", "text"), "date": ("Date", "date"), "week_start": ("Week starting", "date"),
    "month_start": ("Month starting", "date"), "weekday": ("Weekday", "text"), "hour": ("Hour", "text"),
    "supplier_name": ("Supplier", "text"), "other_name": ("Bought with", "text"),
    "status": ("Status", "text"), "measure": ("Measure", "text"), "band": ("Band", "text"),
    "sales_value": ("Sales value (incl. tax)", "money"), "refunds": ("Refunds (incl. tax)", "money"),
    "net_sales": ("Net sales (incl. tax)", "money"), "net_revenue": ("Net revenue (excl. tax)", "money"),
    "cogs": ("Cost of goods sold", "money"), "gross_profit": ("Gross profit", "money"),
    "margin_pct": ("Gross margin %", "percent"), "discounts": ("Discounts", "money"),
    "transactions": ("Transactions", "count"),
    "avg_transaction_value": ("Average transaction (incl. tax)", "money"),
    "units": ("Units sold", "quantity"), "returned_units": ("Units returned", "quantity"),
    "units_change": ("Change in units", "quantity"), "share_pct": ("Share of total %", "percent"),
    "profit_share_pct": ("Share of gross profit %", "percent"), "days": ("Days", "count"),
    "avg_sales_per_day": ("Average sales per day", "money"), "change": ("Change", "money"),
    "change_pct": ("Change %", "percent"), "trend": ("Trend", "text"), "unusual": ("Last 7 days", "text"),
    "last_7_days_units": ("Units, last 7 days", "quantity"),
    "typical_week_units": ("Typical week, units", "quantity"),
    "recent_stockout_days": ("Stockout days, last 7", "count"),
    "stock_value": ("Stock value (at cost)", "money"), "sellable_value": ("Sellable", "money"),
    "held_value": ("Quarantined", "money"), "expired_value": ("Expired", "money"),
    "unexpired_value": ("Not expired", "money"), "quantity": ("Quantity", "quantity"),
    "sellable_qty": ("Sellable now", "quantity"), "turns": ("Inventory turns", "ratio"),
    "last_sale_date": ("Last sale", "date"), "days_since_sale": ("Days without a sale", "count"),
    "new_product": ("New product", "text"), "days_of_cover": ("Days of cover", "days"),
    "stockout_days": ("Stockout days", "count"), "loss_value": ("Wastage and expiry loss", "money"),
    "adjustment_value": ("Stock adjustments", "money"), "products": ("Products", "count"),
    "purchase_value": ("Purchases received", "money"), "receipts": ("Deliveries", "count"),
    "avg_unit_cost": ("Average unit cost", "cost"),
    "avg_cost_change_pct": ("Unit cost change %", "percent"),
    "outstanding_value": ("Outstanding value", "money"), "orders": ("Orders", "count"),
    "sales_together": ("Sales with both", "count"),
    "share_of_first_pct": ("% of the first's sales", "percent"),
    "share_of_other_pct": ("% of the other's sales", "percent"), "lift": ("Lift", "ratio"),
    "smallest_value": ("Smallest sale", "money"), "largest_value": ("Largest sale", "money"),
    "median_value": ("Median sale", "money"), "p90_value": ("90th percentile sale", "money"),
    "median_lines": ("Median lines", "days"), "p90_lines": ("90th percentile lines", "days"),
}
HIDDEN = {"product_id", "other_product_id", "category_id", "supplier_id", "change_note"}


# ---------------------------------------------------------------- the read-only guard
@contextmanager
def read_only():
    """Everything inside runs in a transaction that cannot write and has a time limit.

    The transaction is always rolled back, so both settings end with it, also when this
    is nested inside another transaction. On its own it reads one snapshot, so totals
    and rows agree.
    """
    outermost = not connection.in_atomic_block
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                if outermost:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                else:
                    cursor.execute("SELECT set_config('transaction_read_only', 'on', true)")
                cursor.execute("SELECT set_config('statement_timeout', %s, true)", [str(TIMEOUT_MS)])
            try:
                yield
            finally:
                transaction.set_rollback(True)
    except OperationalError as error:
        if isinstance(error.__cause__, psycopg.errors.QueryCanceled):
            raise ServiceError(
                "The analysis took too long and was stopped. Choose a shorter period or fewer products.",
                code="QUERY_TOO_LARGE", status=503,
            ) from error
        raise


# ---------------------------------------------------------------- checking requests
def _require(user, permissions):
    for permission in permissions:
        require(user, permission)


def _page(limit, direction):
    if not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise ServiceError(f"The limit is 1 to {MAX_LIMIT}.", details={"field": "limit"})
    values.choice(direction, "direction", ["asc", "desc"])


def _products(product_ids):
    if product_ids is None:
        return None
    if not 1 <= len(product_ids) <= MAX_PRODUCTS:
        raise ServiceError(f"Choose 1 to {MAX_PRODUCTS} products.", details={"field": "product_ids"})
    ids = [values.parse_int(item, "product", minimum=1) for item in product_ids]
    _known(Product, ids, "product")
    return ids


def _known(model, ids, name):
    """Refuses ids that match no record, which would otherwise report zero."""
    unknown = set(ids) - set(model.objects.filter(id__in=ids).values_list("id", flat=True))
    if unknown:
        raise ServiceError(
            f"There is no such {name}.", code="NOT_FOUND", status=404, details={f"{name}_ids": sorted(unknown)}
        )


def _category(name):
    """(ids, note) for a category name, or (None, None) when none was asked for."""
    if name is None:
        return None, None
    found = list(Category.objects.filter(name__iexact=str(name).replace("\x00", "").strip()))
    if not found:
        known = sorted(set(Category.objects.values_list("name", flat=True)))
        raise ServiceError(
            "There is no category with that name.", details={"field": "category", "categories": known[:200]}
        )
    ids = [category.id for category in found]
    note = None
    if Category.objects.filter(parent_id__in=ids).exists():
        note = "Products in subcategories of this category are not included."
    return ids, note


# ---------------------------------------------------------------- the result shape
def _unit(key):
    return FIELDS.get(key.removeprefix("previous_"), ("", "text"))[1]


def _plain(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return f"{value:f}"
    return value


def _figure(key, value):
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return None
    return _plain(calc.text(value, _unit(key)))


def _row(row):
    return {key: _figure(key, value) for key, value in row.items()}


def _total(key, entry):
    result = {}
    for name, value in entry.items():
        if name == "change_note":
            result[name] = value
        elif name == "change_pct":
            result[name] = _figure("change_pct", value)
        elif name == "change":
            unit_key = "share_pct" if _unit(key) == "percent" else key
            result[name] = _figure(unit_key, value)
        else:
            result[name] = _figure(key, value)
    return result


def _quality(data, period):
    status, notes = "complete", []
    if data["coverage"] == periods.NOT_RECORDED:
        status = "not_recorded"
        notes.append("Nothing is recorded for this period, so no figure is given. It is not zero.")
    elif data["coverage"] == periods.PARTIAL:
        status = "partial"
        notes.append(f"Records start on {data['first_recorded']}. Earlier days are missing, not zero.")
    if period is not None and not period.finished:
        if status == "complete":
            status = "partial"
        notes.append("The period is not finished: it includes today.")
    if data["estimates"]:
        if status == "complete":
            status = "includes_estimates"
        notes += data["estimates"]
    notes += data["notes"]
    source = stats.data_source()
    if source != "STORE":
        notes.append("This installation holds synthetic demonstration data.")
    return {"status": status, "notes": notes}


def _result(report, data, limit, period=None, earlier=None, basis="", filters=None, **extra):
    items = data["items"]
    count = data.get("total_count", len(items))
    # A series in time order is shown whole; it is limited when it is built.
    shown = items if data.get("series") else items[:limit]
    rows = [_row(item) for item in shown]
    keys = list(dict.fromkeys(key for row in rows for key in row if key not in HIDDEN))
    names = list(dict.fromkeys([*data["totals"], *keys]))
    result = {
        "report": report,
        "as_of": clock.now().isoformat(),
        "timezone": settings.TIME_ZONE,
        "currency": settings.CURRENCY,
        "data_source": stats.data_source(),
        "period": None if period is None else {k: _plain(v) for k, v in period.as_dict().items()},
        "comparison": None if earlier is None else {
            "from": earlier.start.isoformat(), "to": earlier.end.isoformat(), "days": earlier.days,
            "basis": basis,
        },
        "filters": filters or {},
        "totals": {key: _total(key, entry) for key, entry in data["totals"].items()},
        "columns": [
            {"key": key, "label": FIELDS.get(key, (_previous_label(key), ""))[0], "unit": _unit(key)}
            for key in keys
        ],
        "total_count": count,
        "truncated": count > len(rows),
        "items": rows,
        "definitions": {
            name: calc.DEFINITIONS[name] for name in names if name in calc.DEFINITIONS
        },
        "quality": _quality(data, period),
        **extra,
    }
    if earlier is not None and earlier.days != period.days:
        result["quality"]["notes"].append(
            f"The earlier period has {earlier.days} days and this one {period.days}."
        )
    return result


def _previous_label(key):
    base = key.removeprefix("previous_")
    if base != key and base in FIELDS:
        return f"Earlier: {FIELDS[base][0][0].lower()}{FIELDS[base][0][1:]}"
    return key.replace("_", " ").capitalize()


# ---------------------------------------------------------------- observations
def _observations(result, measure):
    """Plain sentences made from the figures. They state what changed, never why."""
    found = []
    totals = result["totals"]
    label = FIELDS[measure][0]
    entry = totals.get(measure, {})
    if entry.get("change") is not None:
        change = Decimal(entry["change"])
        word = "rose" if change > 0 else "fell" if change < 0 else "did not change"
        percent = f" ({entry['change_pct']}%)" if entry.get("change_pct") else ""
        if change:
            found.append(f"{label} {word} from {entry['previous']} to {entry['value']}{percent}.")
        else:
            found.append(f"{label} {word}: {entry['value']}.")
        parts = [
            f"{FIELDS[key][0].lower()} from {totals[key]['previous']} to {totals[key]['value']}"
            for key in ("transactions", "avg_transaction_value")
            if key in totals and totals[key].get("previous") is not None and totals[key].get("value") is not None
        ]
        if parts:
            found.append(f"Over the same periods: {'; '.join(parts)}. The records do not show why.")
    elif entry.get("change_note") and entry.get("value") is not None:
        found.append(f"{label} is {entry['value']}; no change is given because {entry['change_note']}.")

    changed = [row for row in result["items"] if row.get("change") is not None and "name" in row]
    if changed:
        highest = max(changed, key=lambda row: Decimal(row["change"]))
        lowest = min(changed, key=lambda row: Decimal(row["change"]))
        if Decimal(highest["change"]) > 0:
            found.append(f"Largest rise among the rows shown: {highest['name']} ({highest['change']}).")
        if Decimal(lowest["change"]) < 0:
            found.append(f"Largest fall among the rows shown: {lowest['name']} ({lowest['change']}).")

    trend = result.get("trend")
    if trend:
        sentences = {
            "not_enough_history": f"There are {trend['weeks']} complete weeks; a trend needs at least "
                                  f"{calc.TREND_WEEKS}.",
            "consistent_rise": f"Weekly net revenue rose consistently over {trend['weeks']} complete weeks.",
            "consistent_fall": f"Weekly net revenue fell consistently over {trend['weeks']} complete weeks.",
            "no_consistent_trend": f"No consistent trend in weekly net revenue over {trend['weeks']} complete "
                                   "weeks.",
        }
        found.append(sentences[trend["verdict"]])
    return found


# ---------------------------------------------------------------- reports
def sales_report(user, *, period="this_month", from_date=None, to_date=None, compare="none",
                 compare_from=None, compare_to=None, group_by="none", product_ids=None, category=None,
                 sort_by=None, direction="desc", min_net_revenue=None, include_trend=False,
                 flag_unusual=False, limit=20):
    _require(user, SALES_PERMISSIONS)
    _page(limit, direction)
    with read_only():
        ids = _products(product_ids)
        category_ids, category_note = _category(category)
        chosen = periods.resolve(period, from_date, to_date)
        earlier, basis = periods.comparison(chosen, compare, compare_from, compare_to)
        minimum = None
        if min_net_revenue not in (None, ""):
            minimum = values.parse_decimal(min_net_revenue, "min_net_revenue", 2)
        data = sales.report(
            chosen, earlier, group_by, ids, category_ids, sort_by, direction == "desc", minimum,
            include_trend, flag_unusual,
        )
        if category_note:
            data["notes"].append(category_note)
        if group_by in ("day", "week", "month", "weekday"):
            data["notes"].append("A day without sales may be a day the shop was closed; the records cannot tell.")
        filters = {
            key: value for key, value in
            {"product_ids": ids, "category": category, "min_net_revenue": min_net_revenue}.items()
            if value not in (None, "")
        }
        result = _result(
            "sales", data, limit, chosen, earlier, basis, filters, group_by=group_by, sort_by=sort_by,
            direction=direction, trend=data["trend"],
        )
        result["observations"] = _observations(result, "net_revenue")
    return result


def basket_report(user, *, period="last_30_days", from_date=None, to_date=None, product_id=None,
                  min_sales=baskets.MIN_SALES, limit=20):
    _require(user, SALES_PERMISSIONS)
    _page(limit, "desc")
    with read_only():
        if not isinstance(min_sales, int) or not baskets.MIN_SALES <= min_sales <= 10**9:
            raise ServiceError(
                f"The minimum number of sales is at least {baskets.MIN_SALES}.", details={"field": "min_sales"}
            )
        if product_id is not None:
            product_id = values.parse_int(product_id, "product", minimum=1)
            _known(Product, [product_id], "product")
        chosen = periods.resolve(period, from_date, to_date, max_days=baskets.MAX_DAYS)
        data = baskets.report(chosen, product_id, min_sales)
        filters = {"min_sales": min_sales, **({"product_id": product_id} if product_id else {})}
        result = _result(
            "baskets", data, limit, chosen, filters=filters,
            distribution=[_row(row) for row in data["distribution"]],
        )
        result["observations"] = []
    return result


def inventory_value_report(user, *, on_date=None, group_by="category", limit=20):
    _require(user, STOCK_PERMISSIONS)
    _page(limit, "desc")
    with read_only():
        day = on_date or clock.today()
        data = inventory.value(day, group_by)
        result = _result(
            "inventory_value", data, limit, filters={"on_date": day.isoformat()}, group_by=group_by,
        )
        result["observations"] = []
    return result


def inventory_performance_report(user, *, period="last_30_days", from_date=None, to_date=None,
                                 group_by="product", category=None, product_ids=None,
                                 min_days_without_sale=None, sort_by="stock_value", direction="desc", limit=20):
    _require(user, STOCK_PERMISSIONS)
    _page(limit, direction)
    with read_only():
        ids = _products(product_ids)
        category_ids, category_note = _category(category)
        chosen = periods.resolve(period, from_date, to_date)
        if min_days_without_sale is not None:
            min_days_without_sale = values.parse_int(
                min_days_without_sale, "min_days_without_sale", minimum=1, maximum=3650
            )
        data = inventory.performance(
            chosen, group_by, ids, category_ids, min_days_without_sale, sort_by, direction == "desc"
        )
        if category_note:
            data["notes"].append(category_note)
        filters = {
            key: value for key, value in
            {"product_ids": ids, "category": category, "min_days_without_sale": min_days_without_sale}.items()
            if value is not None
        }
        result = _result(
            "inventory_performance", data, limit, chosen, filters=filters, group_by=group_by,
            sort_by=sort_by, direction=direction,
        )
        result["observations"] = []
    return result


def procurement_report(user, *, view="received", period="this_month", from_date=None, to_date=None,
                       compare="none", compare_from=None, compare_to=None, group_by="none",
                       supplier_id=None, product_ids=None, sort_by=None, direction="desc", limit=20):
    _require(user, PROCUREMENT_PERMISSIONS)
    _page(limit, direction)
    with read_only():
        ids = _products(product_ids)
        if supplier_id is not None:
            supplier_id = values.parse_int(supplier_id, "supplier", minimum=1)
            _known(Supplier, [supplier_id], "supplier")
        chosen = periods.resolve(period, from_date, to_date)
        earlier, basis = periods.comparison(chosen, compare, compare_from, compare_to)
        data = procurement.report(
            chosen, view, earlier, group_by, supplier_id, ids, sort_by, direction == "desc"
        )
        if data.get("series") and len(data["items"]) > sales.MAX_SERIES_ROWS:
            raise ServiceError("Choose a shorter period.", details={"field": "period"})
        filters = {
            key: value for key, value in {"supplier_id": supplier_id, "product_ids": ids}.items()
            if value is not None
        }
        outstanding = data.get("as_of_now", False)
        extra = {"view": view, "group_by": group_by, "sort_by": sort_by, "direction": direction}
        if outstanding:
            extra["by_status"] = [_row(row) for row in data["by_status"]]
        result = _result(
            "procurement", data, limit, None if outstanding else chosen, earlier, basis, filters, **extra
        )
        result["observations"] = [] if outstanding else _observations(result, "purchase_value")
    return result

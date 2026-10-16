"""The tools of docs/design/MCP_TOOL_SPECIFICATION.md.

Each takes the signed-in user and validated arguments and calls a query or service.
Identity never comes from an argument. None of them approves, sends, receives, sells,
adjusts or disposes of anything.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Optional

from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field

from apps.analytics import periods, service as reports
from apps.analytics import queries as analytics
from apps.assistant import proposals
from apps.catalog import queries as catalog
from apps.catalog.models import Product
from apps.core import clock, values
from apps.core.errors import ServiceError, get_or_404
from apps.expiry import services as expiry
from apps.forecasting import demand, stats
from apps.forecasting.models import Forecast, ModelRun
from apps.inventory import fefo, queries as stock
from apps.inventory.models import Batch
from apps.procurement import queries as procurement, replenishment, shortage
from apps.procurement.models import PurchaseOrder
from apps.stocktake import queries as stocktakes
from apps.suppliers.models import Supplier, SupplierProduct

ZERO = Decimal("0")


class Input(BaseModel):
    """Unknown fields are rejected and values are not silently converted."""

    model_config = ConfigDict(extra="forbid", strict=True)


Limit = Annotated[int, Field(ge=1, le=100, description="Maximum items to return.")]
Id = Annotated[int, Field(ge=1, le=10**12)]
Ids = Annotated[list[Id], Field(min_length=1, max_length=100)]
# JSON has no date type, so dates are the one value read from text.
Date = Annotated[date, Field(strict=False, description="YYYY-MM-DD")]


@dataclass
class Tool:
    name: str
    description: str
    permissions: tuple
    arguments: type
    run: object


TOOLS = {}


def tool(permissions, arguments):
    """`permissions` is one permission or a tuple of them; the user needs every one."""
    if isinstance(permissions, str):
        permissions = (permissions,)

    def register(function):
        TOOLS[function.__name__] = Tool(
            function.__name__, " ".join(function.__doc__.split()), permissions, arguments, function
        )
        return function

    return register


class InsufficientData(ServiceError):
    def __init__(self, message):
        super().__init__(message, code="INSUFFICIENT_DATA", status=409)


def listing(items, limit, **extra):
    items = list(items)
    return {"total_count": len(items), "truncated": len(items) > limit, "items": items[:limit], **extra}


def _quantity(value):
    return None if value is None else f"{Decimal(value).quantize(Decimal('0.001')):f}"


# ------------------------------------------------------------------ products and suppliers
class SearchProducts(Input):
    query: Annotated[str, Field(min_length=1, max_length=100, description="Name, SKU or barcode.")]
    status: Optional[Literal["ACTIVE", "INACTIVE", "DISCONTINUED"]] = None
    limit: Limit = 20


@tool("catalog.view", SearchProducts)
def search_products(user, args):
    """Find products by name, SKU or barcode. Use this first when it is unclear which
    product is meant; if several match, ask the user which one."""
    return listing(({
        "product_id": p.id, "sku": p.sku, "name": p.name, "category": p.category.name,
        "unit": p.unit.name, "status": p.status,
    } for p in catalog.search(args.query, args.status)), args.limit)


class SearchSuppliers(Input):
    query: Optional[Annotated[str, Field(max_length=100)]] = None
    limit: Limit = 20


@tool("suppliers.view", SearchSuppliers)
def search_suppliers(user, args):
    """Find suppliers by name, to get a supplier_id."""
    found = Supplier.objects.all()
    if args.query:
        found = found.filter(name__icontains=args.query)
    return listing(
        ({"supplier_id": s.id, "name": s.name, "is_active": s.is_active} for s in found), args.limit
    )


# ------------------------------------------------------------------ stock and expiry
class InventoryStatus(Input):
    product_ids: Optional[Ids] = None
    category_id: Optional[Id] = None
    only_low_stock: bool = False
    limit: Limit = 20


@tool("stock.view", InventoryStatus)
def get_inventory_status(user, args):
    """Current sellable, expired and quarantined quantities, with quantities on order.
    Call this for questions about stock levels or low stock."""
    products = Product.objects.select_related("unit")
    if args.product_ids:
        products = products.filter(id__in=args.product_ids)
    if args.category_id:
        products = products.filter(category_id=args.category_id)
    rows = stock.stock_rows(products)
    if args.only_low_stock:
        rows = [row for row in rows if row["low"]]
    ids = [row["product"].id for row in rows]
    ordered = replenishment.outstanding_by_product(ids)
    expires = stock.next_expiry(ids)
    return listing(({
        "product_id": r["product"].id, "sku": r["product"].sku, "name": r["product"].name,
        "unit": r["product"].unit.name, "sellable_qty": _quantity(r["available"]),
        "expired_qty": _quantity(r["expired"]), "quarantined_qty": _quantity(r["quarantined"]),
        "outstanding_po_qty": _quantity(ordered.get(r["product"].id, ZERO)),
        "safety_stock": _quantity(r["product"].safety_stock),
        "reorder_point": _quantity(r["product"].reorder_point), "below_reorder_point": r["low"],
        "next_expiry_date": expires.get(r["product"].id),
    } for r in rows), args.limit)


class ExpiringBatches(Input):
    within_days: Annotated[int, Field(ge=0, le=365)] = 7
    include_expired: bool = False
    product_id: Optional[Id] = None
    limit: Limit = 20


@tool("stock.view", ExpiringBatches)
def get_expiring_batches(user, args):
    """Batches with stock whose expiry date is from today to today plus within_days, with
    their total stock value. These may well sell in time: for stock AT RISK of being wasted
    use get_expiry_risk.
    Already expired batches are listed separately when include_expired is true."""
    today = clock.today()
    batches = stock.expiring_batches(args.within_days)
    if args.product_id:
        batches = batches.filter(product_id=args.product_id)

    def item(b):
        return {
            "batch_id": b.id, "batch_number": b.batch_number, "product_id": b.product_id,
            "name": b.product.name, "unit": b.product.unit.name, "expiry_date": b.expiry_date,
            "days_left": (b.expiry_date - today).days,
            "qty_remaining": _quantity(b.qty_remaining), "unit_cost": b.unit_cost,
            "stock_value": values.money(b.value), "hold_status": b.hold_status,
        }

    upcoming = [item(b) for b in batches.filter(expiry_date__gte=today)]
    # Added up here, over every matching batch, so that no caller has to add figures.
    result = listing(upcoming, args.limit, stock_value_total=sum((i["stock_value"] for i in upcoming), ZERO))
    if args.include_expired:
        expired = [item(b) for b in batches.filter(expiry_date__lt=today)]
        result.update(
            expired_total_count=len(expired), expired_truncated=len(expired) > args.limit,
            expired_items=expired[: args.limit],
        )
    return result


class ExpiryRisk(Input):
    min_level: Literal["LOW", "MEDIUM", "HIGH"] = "HIGH"
    product_id: Optional[Id] = None
    limit: Limit = 20


@tool("stock.view", ExpiryRisk)
def get_expiry_risk(user, args):
    """Batches likely to expire before they sell, based on expected demand, with the value
    at risk and its total. Call this for questions about stock or value at risk of expiring
    or being wasted. These are estimates, not facts."""
    sellable = fefo.sellable(clock.today()).filter(expiry_date__isnull=False)
    if args.product_id:
        sellable = sellable.filter(product_id=args.product_id)
    batches = {b.id: b for b in sellable.select_related("product__unit")}
    risks = expiry.risk_for_products({b.product_id for b in batches.values()})
    wanted = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
    rows, unknown = [], set()
    for batch_id, batch in batches.items():
        risk = risks[batch_id]
        if risk["level"] == "UNKNOWN":
            unknown.add(batch.product_id)
            continue
        if wanted[risk["level"]] < wanted[args.min_level]:
            continue
        excess = risk["excess"]
        rows.append({
            "batch_id": batch_id, "batch_number": batch.batch_number, "product_id": batch.product_id,
            "name": batch.product.name,
            "unit": batch.product.unit.name, "expiry_date": batch.expiry_date,
            "qty_remaining": _quantity(batch.qty_remaining),
            "expected_sold": _quantity(batch.qty_remaining - excess), "excess_qty": _quantity(excess),
            "risk_ratio": _quantity(excess / batch.qty_remaining), "risk_level": risk["level"],
            "value_at_risk": risk["value_at_risk"], "forecast_source": risk["source"],
        })
    rows.sort(key=lambda r: (r["expiry_date"], r["batch_id"]))
    # Added up here, over every matching batch, so that no caller has to add figures.
    total = sum((r["value_at_risk"] for r in rows), ZERO)
    return listing(
        rows, args.limit, estimate=True, value_at_risk_total=total, products_with_unknown_risk=len(unknown)
    )


class BatchSales(Input):
    batch_id: Optional[Id] = None
    product_id: Optional[Id] = None
    from_date: Optional[Date] = None
    to_date: Optional[Date] = None
    limit: Limit = 20


@tool("sales.view", BatchSales)
def get_batch_sales_history(user, args):
    """Sales, cancellations and returns of one batch or of all batches of one product.
    Give exactly one of batch_id or product_id. The default range is the last 30 days."""
    if (args.batch_id is None) == (args.product_id is None):
        raise ServiceError("Give exactly one of batch_id or product_id.")
    end = args.to_date or clock.today()
    start = args.from_date or end - timedelta(days=29)
    if start > end or (end - start).days > 366:
        raise ServiceError("The date range must be in order and at most 366 days.")
    if args.batch_id:
        batches = [get_or_404(Batch.objects, id=args.batch_id)]
    else:
        get_or_404(Product.objects, id=args.product_id)
        batches = list(Batch.objects.filter(product_id=args.product_id))
    rows = []
    for movement in stock.sale_history([b.id for b in batches], start, end):
        sale = (movement.allocation.sale_line.sale if movement.allocation
                else movement.return_line.sale_return.sale)
        rows.append({
            "sold_at": sale.sold_at, "movement_at": movement.occurred_at, "batch_id": movement.batch_id,
            "receipt_number": sale.receipt_number, "qty": _quantity(movement.quantity),
            "movement_type": movement.movement_type,
        })
    summary = [{
        "batch_id": b.id, "batch_number": b.batch_number, "qty_received": _quantity(b.qty_received),
        "qty_remaining": _quantity(b.qty_remaining), "depleted": b.qty_remaining == 0,
        "expiry_date": b.expiry_date,
    } for b in batches]
    return listing(
        rows, args.limit, from_date=start, to_date=end, batch_count=len(summary),
        batches=summary[-args.limit:],
    )


# ------------------------------------------------------------------ sales and demand
class SalesVelocity(Input):
    period_days: Annotated[int, Field(ge=1, le=90)] = 7
    compare_previous: bool = True
    product_ids: Optional[Ids] = None
    sort: Literal["increase", "decrease", "fastest", "slowest"] = "increase"
    limit: Limit = 20


@tool("sales.view", SalesVelocity)
def get_sales_velocity(user, args):
    """How fast products sell: units per in-stock day, by sale date, for the last
    period_days complete days (today is excluded) against the period before. Returns are
    not subtracted. Call this for questions about products selling faster or slower. For
    revenue, profit, totals or rankings use analyse_sales."""
    data = analytics.velocity_change(args.period_days, args.product_ids)
    rows = data["rows"]
    if not args.compare_previous and args.sort in ("increase", "decrease"):
        raise ServiceError("Sorting by change needs compare_previous.")
    field = "change_pct" if args.sort in ("increase", "decrease") else "current_velocity"
    descending = args.sort in ("increase", "fastest")
    # Products without a figure go last.
    rows.sort(key=lambda r: (
        r[field] is None, 0 if r[field] is None else (-r[field] if descending else r[field]), r["product"].name
    ))
    items = []
    for r in rows:
        item = {
            "product_id": r["product"].id, "name": r["product"].name,
            "current_units": _quantity(r["current_units"]),
            "current_returned_units": _quantity(r["current_returned_units"]),
            "current_in_stock_days": r["current_in_stock_days"],
            "current_velocity": _quantity(r["current_velocity"]),
        }
        if args.compare_previous:
            item.update(
                previous_units=_quantity(r["previous_units"]),
                previous_in_stock_days=r["previous_in_stock_days"],
                previous_velocity=_quantity(r["previous_velocity"]), change_pct=r["change_pct"],
            )
        items.append(item)
    return listing(items, args.limit, from_date=data["from"], to_date=data["to"], data_source=stats.data_source())


class DemandForecast(Input):
    product_id: Id
    days: Annotated[int, Field(ge=1, le=28)] = 7


@tool("forecast.view", DemandForecast)
def get_demand_forecast(user, args):
    """Expected daily demand for one product, starting today, from the active model or
    from the moving average of recent sales. Always tell the user which one it is."""
    product = get_or_404(Product.objects, id=args.product_id)
    expected = demand.for_products([product.id])[product.id]
    if expected.source == demand.INSUFFICIENT:
        raise InsufficientData(f"{product.name} has too little in-stock sales history to forecast.")
    today = clock.today()
    warnings, version, generated = [], None, today
    daily = [{"date": today + timedelta(days=i), "quantity": _quantity(expected.over(i + 1) - expected.over(i))}
             for i in range(args.days)]
    if expected.source == demand.MODEL:
        run = ModelRun.objects.get(status=ModelRun.ACTIVE)
        version = run.version
        generated = Forecast.objects.filter(model_run=run, product=product).order_by("-generated_on")[0].generated_on
        if args.days > len(expected.daily):
            warnings.append(f"Days after day {len(expected.daily)} repeat the forecast average.")
    else:
        warnings.append("No fresh model forecast: this is the average of recent in-stock days.")
    if stats.data_source() != ModelRun.STORE:
        warnings.append("This installation holds synthetic demonstration data.")
    accuracy = {r["product"].id: r for r in analytics.forecast_accuracy()["rows"]}.get(product.id)
    wape = None
    if accuracy and accuracy["actual"]:
        wape = _quantity(accuracy["error"] / accuracy["actual"])
    return {
        "product_id": product.id, "name": product.name,
        "source": "model" if expected.source == demand.MODEL else "moving_average",
        "model_version": version, "generated_on": generated, "daily": daily,
        "total": _quantity(expected.over(args.days)), "recent_actual_wape": wape, "warnings": warnings,
    }


# ------------------------------------------------------------------ purchasing
class Recommendations(Input):
    supplier_id: Optional[Id] = None
    product_ids: Optional[Ids] = None
    limit: Limit = 20


@tool("po.view", Recommendations)
def get_reorder_recommendations(user, args):
    """Which products need replenishment now, and how much the application's formula
    suggests. Calculated on request; creates nothing."""
    products = Product.objects.filter(status=Product.ACTIVE)
    if args.product_ids:
        products = products.filter(id__in=args.product_ids)
    rows = replenishment.calculate(products)
    if args.supplier_id:
        rows = [r for r in rows if r["supplier"] and r["supplier"].id == args.supplier_id]
    drafts = dict(
        PurchaseOrder.objects.filter(status=PurchaseOrder.DRAFT)
        .values_list("lines__product_id", "number")
    )
    return listing(({
        "product_id": r["product"].id, "name": r["product"].name,
        "supplier_id": r["supplier"].id if r["supplier"] else None,
        "supplier_name": r["supplier"].name if r["supplier"] else None,
        "lead_days": r["lead_days"], "forecast_qty": _quantity(r["forecast_qty"]),
        "forecast_source": r["forecast_source"], "safety_stock": _quantity(r["safety_stock"]),
        "available": _quantity(r["available"]), "outstanding": _quantity(r["outstanding"]),
        "raw_qty": _quantity(r["raw_qty"]), "suggested_qty": _quantity(r["suggested_qty"]),
        "below_reorder_point": r["available"] + r["outstanding"] <= r["product"].reorder_point,
        "existing_draft_po": drafts.get(r["product"].id), "flags": r["flags"],
    } for r in rows), args.limit)


class Shortage(Input):
    product_id: Id
    days: Annotated[int, Field(ge=7, le=45, description="Days compared with the days before.")] = (
        shortage.WINDOW_DAYS
    )


@tool(shortage.PERMISSIONS, Shortage)
def investigate_shortage(user, args):
    """Why one product is running low and whether to reorder it: stock, demand, open and
    past orders and losses, with each possible explanation tested by fixed rules. Creates
    nothing."""
    return shortage.investigate(user, args.product_id, args.days)


class SupplierProducts(Input):
    supplier_id: Id
    limit: Limit = 20


@tool("suppliers.view", SupplierProducts)
def get_supplier_products(user, args):
    """The products one supplier delivers, with cost, lead time and order rules."""
    supplier = get_or_404(Supplier.objects, id=args.supplier_id)
    links = SupplierProduct.objects.filter(supplier=supplier).select_related("product")
    return listing(({
        "product_id": link.product_id, "name": link.product.name, "supplier_sku": link.supplier_sku,
        "unit_cost": link.unit_cost, "lead_time_days": link.lead_time_days,
        "min_order_qty": _quantity(link.min_order_qty), "order_multiple": _quantity(link.order_multiple),
        "is_preferred": link.is_preferred,
    } for link in links), args.limit, supplier_name=supplier.name)


class DeliveryHistory(Input):
    supplier_id: Optional[Id] = None
    from_date: Optional[Date] = None
    to_date: Optional[Date] = None
    only_delayed: bool = False
    limit: Limit = 20


@tool("po.view", DeliveryHistory)
def get_supplier_delivery_history(user, args):
    """Sent purchase orders with when they arrived. Delayed means received after the
    expected date, or still undelivered past it. Call this for late suppliers."""
    if args.supplier_id:
        get_or_404(Supplier.objects, id=args.supplier_id)
    rows = procurement.delivery_history(args.supplier_id, args.from_date, args.to_date, args.only_delayed)
    items = []
    for row in rows:
        order = row["order"]
        lines = order.lines.all()
        # Quantities in different units cannot be added up.
        one_unit = len({line.product.unit_id for line in lines}) == 1
        items.append({
            "po_number": order.number, "supplier_id": order.supplier_id, "supplier_name": order.supplier.name,
            "submitted_at": order.submitted_at, "expected_date": order.expected_date,
            "first_received_on": row["first_received_on"], "status": order.status,
            "days_late": row["days_late"], "is_overdue": row["is_overdue"],
            "ordered_qty": _quantity(sum(x.ordered_qty for x in lines)) if one_unit else None,
            "received_qty": _quantity(sum(x.received_qty for x in lines)) if one_unit else None,
        })
    result = listing(items, args.limit)
    metrics = []
    names = {item["supplier_id"]: item["supplier_name"] for item in result["items"]}
    for supplier_id in sorted({item["supplier_id"] for item in result["items"]}):
        figures = procurement.supplier_metrics(supplier_id)
        figures.pop("price_changes")
        if not figures["enough_data"]:
            figures["insufficient_data"] = (
                f"{figures['completed_orders']} of {figures['orders_needed']} completed orders."
            )
        # As percentages too, so that no caller has to convert them.
        for share, percent in (("delayed_share", "delayed_percent"), ("fill_rate", "fill_rate_percent")):
            figures[percent] = None if figures[share] is None else round(figures[share] * 100, 1)
        metrics.append({"supplier_id": supplier_id, "supplier_name": names[supplier_id], **figures})
    return {**result, "metrics": metrics}


class OrderStatus(Input):
    po_number: Optional[Annotated[str, Field(max_length=20)]] = None
    supplier_id: Optional[Id] = None
    status: Optional[Literal[
        "DRAFT", "APPROVED", "SUBMITTED", "CONFIRMED", "PARTIALLY_RECEIVED", "RECEIVED", "CLOSED", "CANCELLED"
    ]] = None
    limit: Limit = 20


@tool("po.view", OrderStatus)
def get_purchase_order_status(user, args):
    """Status and lines of purchase orders. Give a po_number or a supplier_id. For what is
    still to arrive across all suppliers use analyse_procurement with view outstanding."""
    if not args.po_number and not args.supplier_id:
        raise ServiceError("Give a po_number or a supplier_id.")
    found = procurement.orders(args.status, args.supplier_id).select_related("approved_by")
    if args.po_number:
        found = found.filter(number__iexact=args.po_number)
        if not found:
            raise ServiceError("Purchase order not found.", code="NOT_FOUND", status=404)
    return listing(({
        "po_number": o.number, "supplier": o.supplier.name, "status": o.status, "origin": o.origin,
        "expected_date": o.expected_date, "approved_by": o.approved_by.username if o.approved_by else None,
        "lines": [{
            "product": x.product.name, "ordered": _quantity(x.ordered_qty),
            "received": _quantity(x.received_qty), "outstanding": _quantity(x.outstanding_qty),
        } for x in o.lines.all()],
    } for o in found), args.limit)


class Discrepancies(Input):
    session_id: Optional[Id] = None
    only_nonzero: bool = True
    limit: Limit = 20


@tool("stocktake.manage", Discrepancies)
def get_stocktake_discrepancies(user, args):
    """Differences between counted and expected stock in a submitted or approved
    stocktake (the latest one by default)."""
    session, lines = stocktakes.discrepancies(args.session_id, args.only_nonzero)
    return listing(({
        "session_id": session.id, "product": line.product.name,
        "batch_number": line.batch.batch_number if line.batch else line.found_batch_number,
        "expected": _quantity(line.expected_at_count), "counted": _quantity(line.counted_qty),
        "variance": _quantity(line.variance),
        "value_impact": None if line.batch is None or line.variance is None
        else values.money(line.variance * line.batch.unit_cost),
        "decision": line.decision, "reason": line.reason,
    } for line in lines), args.limit, session_name=session.name, session_status=session.status,
        started_at=timezone.localtime(session.started_at))


class ProposalLine(Input):
    product_id: Id
    quantity: Annotated[str, Field(pattern=r"^[0-9]+(\.[0-9]{1,3})?$", max_length=20)]


class DraftProposal(Input):
    supplier_id: Id
    lines: Annotated[list[ProposalLine], Field(min_length=1, max_length=100)]
    note: Annotated[str, Field(max_length=500)] = ""


@tool("po.manage", DraftProposal)
def create_draft_purchase_order(user, args):
    """Propose a draft purchase order for one supplier. This does NOT create an order:
    the user must confirm the proposal on the assistant page within 15 minutes, and the
    resulting draft still needs approval. Always say that nothing has been created yet.
    Costs come from the supplier record."""
    action, preview, warnings = proposals.propose(
        user, args.supplier_id, [line.model_dump() for line in args.lines], args.note
    )
    return {
        "status": "AWAITING_CONFIRMATION", "pending_action_id": action.id,
        "expires_at": action.expires_at, "preview": preview, "warnings": warnings,
    }


# ------------------------------------------------------------------ business analytics
# Each tool passes its arguments to apps.analytics.service, which calculates every figure.
PeriodName = Literal[tuple(periods.NAMES)]
Comparison = Literal[tuple(periods.COMPARISONS)]
Direction = Literal["asc", "desc"]
Category = Annotated[str, Field(min_length=1, max_length=100, description="Category name.")]


class SalesAnalysis(Input):
    period: PeriodName = "this_month"
    from_date: Optional[Date] = None
    to_date: Optional[Date] = None
    compare: Comparison = "none"
    compare_from: Optional[Date] = None
    compare_to: Optional[Date] = None
    group_by: Literal["none", "product", "category", "day", "week", "month", "weekday", "hour"] = "none"
    product_ids: Optional[Ids] = None
    category: Optional[Category] = None
    sort_by: Optional[Literal[
        "net_revenue", "sales_value", "units", "gross_profit", "margin_pct", "transactions", "change", "change_pct"
    ]] = None
    direction: Direction = "desc"
    min_net_revenue: Optional[Annotated[str, Field(pattern=r"^[0-9]+(\.[0-9]{1,2})?$", max_length=20)]] = None
    include_trend: bool = False
    flag_unusual: bool = False
    limit: Limit = 20


@tool(reports.SALES_PERMISSIONS, SalesAnalysis)
def analyse_sales(user, args):
    """Sales value, refunds, net revenue, cost of goods sold, gross profit, margin,
    transactions and units for a period: totals, or rows by product, category, day, week,
    month, weekday or hour, optionally compared with an earlier period. custom needs
    from_date and to_date. include_trend tests for a consistent weekly trend; flag_unusual
    marks products or categories whose last 7 days are outside the usual range. Call this
    for questions about revenue, sales totals, profit, margin, growth or decline. To rank,
    set group_by and sort_by. For whether sales are trending set include_trend. For one named
    product set product_ids."""
    return reports.sales_report(user, **args.model_dump())


class BasketAnalysis(Input):
    period: PeriodName = "last_30_days"
    from_date: Optional[Date] = None
    to_date: Optional[Date] = None
    product_id: Optional[Id] = None
    min_sales: Annotated[int, Field(ge=5, le=100000)] = 5
    limit: Limit = 20


@tool(reports.SALES_PERMISSIONS, BasketAnalysis)
def analyse_baskets(user, args):
    """Products bought together in the same sale, and the spread of sale values and sizes,
    for at most 366 days. Use it for the median or typical sale value and the number of
    lines in a typical sale. Give product_id for what is bought with one product. Selling
    together does not show that one causes the other."""
    return reports.basket_report(user, **args.model_dump())


class InventoryValue(Input):
    on_date: Optional[Date] = None
    group_by: Literal["none", "category", "product"] = "category"
    limit: Limit = 20


@tool(reports.STOCK_PERMISSIONS, InventoryValue)
def get_inventory_value(user, args):
    """The value of stock at batch cost, now or at the end of a past date. This is cost,
    not selling price."""
    return reports.inventory_value_report(user, **args.model_dump())


class InventoryPerformance(Input):
    period: PeriodName = "last_30_days"
    from_date: Optional[Date] = None
    to_date: Optional[Date] = None
    group_by: Literal["product", "category"] = "product"
    category: Optional[Category] = None
    product_ids: Optional[Ids] = None
    min_days_without_sale: Optional[Annotated[int, Field(ge=1, le=3650)]] = None
    sort_by: Literal[
        "days_since_sale", "stock_value", "days_of_cover", "turns", "stockout_days", "loss_value"
    ] = "stock_value"
    direction: Direction = "desc"
    limit: Limit = 20


@tool(reports.STOCK_PERMISSIONS, InventoryPerformance)
def analyse_inventory_performance(user, args):
    """How stock performs: stock held now, units sold, cost of goods sold, turns, days
    without a sale, days of cover, stockout days, wastage and adjustments. Call this for
    slow-moving or unsold stock (set min_days_without_sale to the number of days asked
    about), for what takes longest to sell through (sort_by days_of_cover), losses,
    turnover and stockouts."""
    return reports.inventory_performance_report(user, **args.model_dump())


class Procurement(Input):
    view: Literal["received", "outstanding"] = "received"
    period: PeriodName = "this_month"
    from_date: Optional[Date] = None
    to_date: Optional[Date] = None
    compare: Comparison = "none"
    compare_from: Optional[Date] = None
    compare_to: Optional[Date] = None
    group_by: Literal["none", "supplier", "product", "supplier_product", "month"] = "none"
    supplier_id: Optional[Id] = None
    product_ids: Optional[Ids] = None
    sort_by: Optional[Literal["value", "quantity", "avg_cost_change_pct"]] = None
    direction: Direction = "desc"
    limit: Limit = 20


@tool(reports.PROCUREMENT_PERMISSIONS, Procurement)
def analyse_procurement(user, args):
    """Purchasing: the value of goods received by supplier, product or month, with average
    unit cost for products, or (view outstanding) what is still to arrive on open orders.
    Goods received are not payments to suppliers. Group by product or give one product to
    compare unit costs."""
    return reports.procurement_report(user, **args.model_dump())

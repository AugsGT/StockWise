"""Why one product is running low, and whether to reorder it.

Facts are gathered from the existing queries, then fixed rules test each possible
explanation. A finding is a contributing factor seen in the records, never a proven
cause. Nothing is written. The only quantity to order comes from the replenishment
formula.
"""

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db.models import Min, Sum

from apps.accounts.roles import require
from apps.analytics import queries as analytics
from apps.analytics.service import read_only
from apps.catalog.models import Product
from apps.core import clock
from apps.core.errors import ServiceError, get_or_404
from apps.forecasting import demand, stats
from apps.inventory import queries as stock
from apps.inventory.models import Batch, GoodsReceipt, GoodsReceiptLine, StockMovement
from apps.procurement import calculations, queries as procurement, replenishment
from apps.procurement.models import POLine, PurchaseOrder
from apps.suppliers.models import SupplierProduct

PERMISSIONS = ("stock.view", "sales.view", "forecast.view", "po.view", "suppliers.view")

# The days compared with the same number of days before.
WINDOW_DAYS = 14
# How far back orders and stockouts are looked at.
HISTORY_DAYS = 90

# Thresholds of the rules. They are judgements, not measurements.
DEMAND_UP_PCT = Decimal("25")
MIN_IN_STOCK_DAYS = 7
MIN_UNITS = Decimal("10")
LOSS_SHARE = Decimal("0.10")
UNSELLABLE_SHARE = Decimal("0.25")
RECENT_DAYS = 7
MIN_RECENT_DAYS = 4
LAG_RATIO = Decimal("1.25")

SUPPORTED, CONTRADICTED, CANNOT_TELL = "SUPPORTED", "CONTRADICTED", "CANNOT_TELL"
LOW, NOT_LOW = "LOW", "NOT_LOW"
REORDER, NO_ORDER_NEEDED, CHECK_FIRST = "REORDER", "NO_ORDER_NEEDED", "CHECK_FIRST"

ZERO = Decimal("0")
SENT = [PurchaseOrder.SUBMITTED, PurchaseOrder.CONFIRMED, PurchaseOrder.PARTIALLY_RECEIVED]


def _text(value):
    """A quantity as the tools write it."""
    return None if value is None else f"{Decimal(value).quantize(Decimal('0.001')):f}"


class _Report:
    def __init__(self, unit):
        self.unit = unit
        self.evidence = []
        self.findings = []
        self.limitations = []

    def fact(self, measure, label, value, source, unit="", period=None, refs=()):
        entry = {
            "id": f"E{len(self.evidence) + 1}", "measure": measure, "label": label,
            "value": _text(value) if isinstance(value, Decimal) else value, "unit": unit,
            "period": period, "source": source, "refs": list(refs),
        }
        self.evidence.append(entry)
        return entry["id"]

    def finding(self, code, verdict, text, *evidence):
        self.findings.append({"code": code, "verdict": verdict, "text": text, "evidence": list(evidence)})


def investigate(user, product_id, days=WINDOW_DAYS):
    """The whole investigation, read from one snapshot of the database."""
    for permission in PERMISSIONS:
        require(user, permission)
    if not 7 <= days <= 45:
        raise ServiceError("The comparison window is 7 to 45 days.", details={"field": "days"})
    with read_only():
        product = get_or_404(Product.objects.select_related("unit"), id=product_id)
        return _investigate(product, days)


def _investigate(product, days):
    today = clock.today()
    unit = product.unit.name
    report = _Report(unit)
    result = {
        "timezone": settings.TIME_ZONE, "data_source": stats.data_source(),
        "product": {
            "product_id": product.id, "name": product.name, "sku": product.sku, "unit": unit,
            "status": product.status,
        },
        "window_days": days,
    }

    def finish(premise, premise_text, recommendation):
        return {
            **result, "premise": {"verdict": premise, "text": premise_text}, "findings": report.findings,
            "recommendation": recommendation, "evidence": report.evidence, "limitations": report.limitations,
        }

    if product.status != Product.ACTIVE:
        return finish(
            CANNOT_TELL, f"{product.name} is not active, so it is not reordered.",
            _recommendation(CANNOT_TELL, "The product is not active."),
        )

    # ------------------------------------------------------------ stock and demand
    held = stock.stock_status([product.id]).get(product.id, {})
    sellable = held.get("available", ZERO)
    expired, quarantined = held.get("expired", ZERO), held.get("quarantined", ZERO)
    e_stock = report.fact("sellable_qty", "Sellable now", sellable, "inventory.queries.stock_status", unit)
    e_point = report.fact(
        "reorder_point", "Reorder point", product.reorder_point, "catalog.Product", unit
    )
    report.fact("safety_stock", "Safety stock", product.safety_stock, "catalog.Product", unit)

    change = analytics.velocity_change(days, [product.id])
    velocity = change["rows"][0]
    current = {"from": str(change["from"]), "to": str(change["to"])}
    previous = {
        "from": str(change["previous_from"]), "to": str(change["from"] - timedelta(days=1))
    }
    source = "analytics.queries.velocity_change"
    e_now = report.fact(
        "velocity_current", "Units sold per in-stock day", velocity["current_velocity"], source,
        f"{unit} per day", current,
    )
    e_before = report.fact(
        "velocity_previous", "Units sold per in-stock day, before", velocity["previous_velocity"], source,
        f"{unit} per day", previous,
    )
    report.fact(
        "in_stock_days", "In-stock days now and before",
        f"{velocity['current_in_stock_days']} and {velocity['previous_in_stock_days']}", source, "days",
    )

    expected = demand.for_products([product.id], today)[product.id]
    known_demand = expected.source != demand.INSUFFICIENT
    daily = (expected.over(RECENT_DAYS) / RECENT_DAYS).quantize(Decimal("0.001")) if known_demand else None
    e_demand = report.fact(
        "expected_daily_demand",
        {demand.MODEL: "Expected daily demand (forecasting model)",
         demand.MOVING_AVERAGE: "Expected daily demand (average of recent in-stock days)",
         demand.INSUFFICIENT: "Expected daily demand (too little history)"}[expected.source],
        daily, "forecasting.demand.for_products", f"{unit} per day",
    )

    # The formula's own figures. A product that needs nothing still has a row.
    row = replenishment.calculate(Product.objects.filter(id=product.id), include_all=True)[0]
    supplier, lead = row["supplier"], row["lead_days"]
    result["supplier"] = {"supplier_id": supplier.id, "name": supplier.name} if supplier else None
    cover = (sellable / daily).quantize(Decimal("0.1")) if daily else None
    e_cover = report.fact("days_of_cover", "Days of cover", cover and str(cover), "sellable / demand", "days")
    e_lead = report.fact(
        "lead_days", "Lead time", lead, "procurement.replenishment.calculate", "days",
        refs=[supplier.name] if supplier else [],
    )

    below_point = sellable <= product.reorder_point
    runs_out = cover is not None and cover < lead
    low = below_point or runs_out
    if low:
        reasons = []
        if below_point:
            reasons.append(f"sellable stock {_text(sellable)} is at or below the reorder point")
        if runs_out:
            reasons.append(f"it covers about {cover} days and delivery takes {lead}")
        premise = f"{product.name} is low: {' and '.join(reasons)}."
    else:
        premise = (
            f"{product.name} does not look low: sellable stock {_text(sellable)} is above the reorder "
            f"point of {_text(product.reorder_point)}"
            + (f" and covers about {cover} days against a lead time of {lead}." if cover is not None else ".")
        )

    # ------------------------------------------------------------ demand findings
    enough = (
        min(velocity["current_in_stock_days"], velocity["previous_in_stock_days"]) >= MIN_IN_STOCK_DAYS
        and velocity["current_units"] + velocity["previous_units"] >= MIN_UNITS
    )
    if not enough or velocity["change_pct"] is None:
        report.finding(
            "DEMAND_UP", CANNOT_TELL, "Too few in-stock days or sales to compare demand.", e_now, e_before
        )
    elif velocity["change_pct"] >= DEMAND_UP_PCT:
        report.finding(
            "DEMAND_UP", SUPPORTED,
            f"Demand rose {velocity['change_pct']}% against the {days} days before.", e_now, e_before,
        )
    else:
        report.finding(
            "DEMAND_UP", CONTRADICTED,
            f"Demand has not risen much: change of {velocity['change_pct']}% on the {days} days before.",
            e_now, e_before,
        )

    recent = analytics.velocity_change(RECENT_DAYS, [product.id])["rows"][0]
    if known_demand and recent["current_in_stock_days"] >= MIN_RECENT_DAYS and recent["current_velocity"]:
        e_recent = report.fact(
            "velocity_recent", f"Units sold per in-stock day, last {RECENT_DAYS} days",
            recent["current_velocity"], source, f"{unit} per day",
        )
        if recent["current_velocity"] >= daily * LAG_RATIO:
            report.finding(
                "DEMAND_ESTIMATE_LAGS", SUPPORTED,
                "Recent sales are well above the demand used for reordering, so the suggested quantity "
                "may be too small.", e_recent, e_demand,
            )

    # ------------------------------------------------------------ supply
    open_lines = list(
        POLine.objects.filter(
            product=product, purchase_order__status__in=[PurchaseOrder.DRAFT, *PurchaseOrder.OUTSTANDING]
        ).select_related("purchase_order").order_by("purchase_order_id")
    )
    open_lines = [line for line in open_lines if line.outstanding_qty > 0]
    overdue, unsent, drafts, undated = [], [], [], []
    for line in open_lines:
        order = line.purchase_order
        expected_on = order.expected_date
        report.fact(
            "open_order_qty", f"Still to arrive on {order.number} ({order.status.lower()})",
            line.outstanding_qty, "procurement.POLine", unit,
            {"expected": str(expected_on)} if expected_on else None, [order.number],
        )
        entry = (line, report.evidence[-1]["id"])
        if order.status == PurchaseOrder.DRAFT:
            drafts.append(entry)
        elif order.status == PurchaseOrder.APPROVED:
            unsent.append(entry)
        elif expected_on is None:
            undated.append(entry)
        elif expected_on < today:
            overdue.append(entry)

    def numbers(entries):
        return ", ".join(line.purchase_order.number for line, _ in entries)

    def ids(entries):
        return [evidence for _, evidence in entries]

    if overdue:
        report.finding(
            "ORDER_OVERDUE", SUPPORTED, f"Past the expected date and not fully received: {numbers(overdue)}.",
            *ids(overdue),
        )
    elif undated:
        report.finding(
            "ORDER_OVERDUE", CANNOT_TELL, f"No expected date on {numbers(undated)}.", *ids(undated)
        )
    else:
        report.finding("ORDER_OVERDUE", CONTRADICTED, "No order for this product is overdue.")

    if drafts or unsent:
        report.finding(
            "ORDER_NOT_SENT", SUPPORTED,
            f"Ordered but not yet sent to the supplier: {numbers(drafts + unsent)}.", *ids(drafts + unsent),
        )

    nothing_coming = not open_lines
    if low and nothing_coming:
        report.finding(
            "NO_ORDER_PLACED", SUPPORTED, "Nothing is on order or on a draft.", e_stock, e_point
        )
    elif low:
        report.finding("NO_ORDER_PLACED", CONTRADICTED, "An order or draft for this product exists.")

    if low:
        coming = sum((line.outstanding_qty for line in open_lines), ZERO)
        e_coming = report.fact(
            "open_and_draft_qty", "On open and draft orders", coming, "procurement.POLine", unit
        )
        if sellable + coming <= product.reorder_point:
            report.finding(
                "INCOMING_INSUFFICIENT", SUPPORTED,
                "Stock on hand plus everything ordered or drafted does not rise above the reorder point.",
                e_stock, e_coming, e_point,
            )
        else:
            report.finding(
                "INCOMING_INSUFFICIENT", CONTRADICTED,
                "Stock on hand plus what is ordered or drafted would be above the reorder point, if it arrives.",
                e_stock, e_coming, e_point,
            )

    _past_deliveries(report, product, today)

    if supplier:
        figures = procurement.supplier_metrics(supplier.id)
        if figures["enough_data"] and figures["delayed_share"] is not None:
            report.fact(
                "supplier_delayed_percent", f"Orders of {supplier.name} that arrived late, all products",
                str(round(figures["delayed_share"] * 100, 1)), "procurement.queries.supplier_metrics",
                "percent", {"days": figures["period_days"]},
            )

    # ------------------------------------------------------------ losses and settings
    if expired or quarantined:
        e_bad = report.fact(
            "unsellable_qty", "Expired or quarantined", expired + quarantined,
            "inventory.queries.stock_status", unit,
        )
        if expired + quarantined >= (sellable + expired + quarantined) * UNSELLABLE_SHARE:
            report.finding(
                "STOCK_UNSELLABLE", SUPPORTED,
                f"{_text(expired + quarantined)} on hand cannot be sold (expired or quarantined).",
                e_bad, e_stock,
            )

    if low:
        _losses(report, product, today, days)
        _stockouts(report, product, today)

    if known_demand:
        lead_demand = expected.over(lead)
        e_lead_demand = report.fact(
            "lead_time_demand", "Expected demand over the lead time", lead_demand,
            "forecasting.demand.for_products", unit,
        )
        if product.reorder_point < lead_demand:
            report.finding(
                "REORDER_POINT_LOW", SUPPORTED,
                "The reorder point is below the demand expected while a delivery is on its way.",
                e_point, e_lead_demand,
            )
        else:
            report.finding(
                "REORDER_POINT_LOW", CONTRADICTED, "The reorder point covers the lead time.",
                e_point, e_lead_demand,
            )
    else:
        report.finding("REORDER_POINT_LOW", CANNOT_TELL, "There is no demand estimate to compare with.")

    if _ledger_matches(product):
        report.finding("RECORDS_INCONSISTENT", CONTRADICTED, "The stock balances match the movement ledger.")
    else:
        report.finding("RECORDS_INCONSISTENT", SUPPORTED, "A stock balance does not match its movement ledger.")

    # ------------------------------------------------------------ recommendation
    report.limitations.append(
        "Lost sales, promotions, seasons and events outside the store's records are not examined."
    )
    if velocity["current_in_stock_days"] < days or velocity["previous_in_stock_days"] < days:
        report.limitations.append(
            "Days that ran out are left out of the sales rate, so demand may be understated."
        )
    if result["data_source"] != "STORE":
        report.limitations.append("This installation holds synthetic demonstration data.")

    recommendation = _decide(report, product, row, known_demand, overdue, unsent, drafts, [e_cover, e_lead])
    return finish(LOW if low else NOT_LOW, premise, recommendation)


def _past_deliveries(report, product, today):
    """Late and short deliveries of this product on orders sent recently."""
    lines = list(
        POLine.objects.filter(
            product=product, purchase_order__submitted_at__date__gte=today - timedelta(days=HISTORY_DAYS)
        ).exclude(purchase_order__status=PurchaseOrder.CANCELLED).select_related("purchase_order")
    )
    first = dict(
        GoodsReceiptLine.objects.filter(
            product=product, receipt__status=GoodsReceipt.POSTED,
            receipt__purchase_order__in=[line.purchase_order_id for line in lines],
        ).values_list("receipt__purchase_order_id").annotate(day=Min("receipt__business_date")).order_by()
    )
    dated, late, judged, short = [], [], [], []
    for line in lines:
        order = line.purchase_order
        arrived = first.get(order.id)
        if arrived and order.expected_date:
            dated.append(order.number)
            if arrived > order.expected_date:
                late.append(order.number)
        if order.status in [PurchaseOrder.PARTIALLY_RECEIVED, *procurement.COMPLETED]:
            judged.append(order.number)
            if line.received_qty < line.ordered_qty:
                short.append(order.number)

    for code, bad, checked, what in [
        ("LATE_DELIVERY", late, dated, "arrived after the expected date"),
        ("SHORT_DELIVERY", short, judged, "delivered less than ordered"),
    ]:
        period = {"from": str(today - timedelta(days=HISTORY_DAYS)), "to": str(today)}
        if not checked:
            report.finding(code, CANNOT_TELL, f"No recent delivery of this product to check ({HISTORY_DAYS} days).")
            continue
        evidence = report.fact(
            code.lower(), f"Recent orders that {what}", f"{len(bad)} of {len(checked)}", "procurement.POLine",
            "orders", period, sorted(bad),
        )
        if bad:
            report.finding(code, SUPPORTED, f"{len(bad)} of {len(checked)} recent orders {what}.", evidence)
        else:
            report.finding(code, CONTRADICTED, f"None of {len(checked)} recent orders {what}.", evidence)


def _losses(report, product, today, days):
    start = today - timedelta(days=days)
    movements = StockMovement.objects.filter(product=product, business_date__range=(start, today))
    out = movements.filter(quantity__lt=0).exclude(movement_type="RECEIPT_REVERSAL")
    total = -(out.aggregate(total=Sum("quantity"))["total"] or ZERO)
    lost = -(out.filter(movement_type__in=["WASTAGE", "EXPIRY_DISPOSAL", "ADJUSTMENT"])
             .aggregate(total=Sum("quantity"))["total"] or ZERO)
    if not total:
        report.finding("STOCK_LOST", CANNOT_TELL, "No stock left the shelf in this period.")
        return
    period = {"from": str(start), "to": str(today)}
    evidence = [
        report.fact("outflow_qty", "Stock that left", total, "inventory.StockMovement", report.unit, period),
        report.fact(
            "lost_qty", "Of which wasted, expired or adjusted down", lost, "inventory.StockMovement",
            report.unit, period,
        ),
    ]
    share = (lost / total * 100).quantize(Decimal("0.1"))
    verdict = SUPPORTED if lost >= total * LOSS_SHARE else CONTRADICTED
    report.finding("STOCK_LOST", verdict, f"{share}% of the stock that left was lost, not sold.", *evidence)


def _stockouts(report, product, today):
    rows = stats.compute([product.id], start=today - timedelta(days=HISTORY_DAYS), end=today - timedelta(days=1))
    out = [row.date for row in rows if row.was_out_of_stock]
    report.fact(
        "stockout_days", "Days that ran out of stock", len(out), "forecasting.stats.compute", "days",
        {"days": HISTORY_DAYS}, [f"last on {max(out)}"] if out else [],
    )


def _ledger_matches(product):
    batches = set(Batch.objects.filter(product=product).values_list("id", flat=True))
    return not batches & {entry["batch_id"] for entry in stock.reconcile()}


def _recommendation(status, reason, **extra):
    return {
        "status": status, "reason": reason, "suggested_qty": None, "supplier_id": None,
        "supplier_name": None, "alternative_qty": None, "alternative_assumes": None, "evidence": [], **extra,
    }


def _decide(report, product, row, known_demand, overdue, unsent, drafts, evidence):
    supplier, quantity = row["supplier"], row["suggested_qty"]
    if not _ledger_matches(product):
        return _recommendation(CANNOT_TELL, "The stock balance does not match its ledger. Check the stock first.")
    if not known_demand:
        return _recommendation(
            CANNOT_TELL, "There is too little sales history to estimate demand. Decide by hand."
        )
    if supplier is None:
        return _recommendation(CANNOT_TELL, "No preferred supplier is set for this product.")

    evidence = [
        report.fact(
            "forecast_qty", "Demand expected over lead time and review period", row["forecast_qty"],
            "procurement.replenishment.calculate", report.unit,
        ),
        report.fact(
            "available_for_formula", "Stock counted by the formula", row["available"],
            "procurement.replenishment.calculate", report.unit,
        ),
        report.fact(
            "outstanding_qty", "Counted as still to arrive", row["outstanding"],
            "procurement.replenishment.calculate", report.unit,
        ),
        *evidence,
    ]
    common = {
        "suggested_qty": _text(quantity), "supplier_id": supplier.id, "supplier_name": supplier.name,
        "evidence": evidence,
    }

    doubtful = overdue + unsent
    if doubtful:
        link = SupplierProduct.objects.get(supplier=supplier, product=product)
        missing = sum((line.outstanding_qty for line, _ in doubtful), ZERO)
        _, without = calculations.replenishment(
            row["forecast_qty"], row["safety_stock"], row["available"], row["outstanding"] - missing,
            link.min_order_qty, link.order_multiple,
        )
        if without != quantity:
            names = ", ".join(line.purchase_order.number for line, _ in doubtful)
            return _recommendation(
                CHECK_FIRST,
                f"The formula counts {names} as on the way, but it is overdue or was never sent. "
                "Check with the supplier before deciding.",
                alternative_qty=_text(without), alternative_assumes=f"{names} does not arrive", **common,
            )
    if quantity > 0 and drafts:
        names = ", ".join(line.purchase_order.number for line, _ in drafts)
        return _recommendation(
            CHECK_FIRST, f"A draft order already holds this product ({names}). Review it first.", **common
        )
    if quantity > 0:
        return _recommendation(REORDER, "The replenishment formula suggests an order.", **common)
    reason = "The replenishment formula gives zero: stock and open orders cover the expected demand."
    if "review" in row["flags"]:
        reason += " Stock is still at or below the reorder point, so check that setting."
    return _recommendation(NO_ORDER_NEEDED, reason, **common)

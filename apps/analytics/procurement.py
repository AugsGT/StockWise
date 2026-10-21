"""Goods received and orders still to arrive. Neither is money paid to a supplier."""

from decimal import Decimal

from django.db.models import Count, DecimalField, ExpressionWrapper, F, Min, Q, Sum
from django.db.models.functions import Round, TruncMonth

from apps.analytics import calculations as calc
from apps.analytics import periods
from apps.catalog.models import Product
from apps.core.errors import ServiceError
from apps.inventory.models import GoodsReceipt, GoodsReceiptLine
from apps.procurement.models import POLine, PurchaseOrder
from apps.suppliers.models import Supplier

ZERO = Decimal("0")
VIEWS = ["received", "outstanding"]
GROUPS = ["none", "supplier", "product", "supplier_product", "month"]
PRODUCT_GROUPS = ["product", "supplier_product"]
SORTS = ["value", "quantity", "avg_cost_change_pct"]
# Opening stock was not bought in the period it was entered.
PURCHASE_KINDS = [GoodsReceipt.PO, GoodsReceipt.DIRECT]

COST_NOTE = (
    "Costs are used as entered, which the store owner has confirmed exclude purchase tax. The system "
    "records no freight, rebates or payments."
)


def _money(expression):
    exact = ExpressionWrapper(expression, output_field=DecimalField(max_digits=20, decimal_places=7))
    return Sum(Round(exact, 2))


def first_purchase_date():
    return GoodsReceipt.objects.filter(
        status=GoodsReceipt.POSTED, kind__in=PURCHASE_KINDS
    ).aggregate(first=Min("business_date"))["first"]


def _check(view, group, sort_by, earlier, single_product):
    if view not in VIEWS:
        raise ServiceError("Unknown view.", details={"field": "view", "allowed": VIEWS})
    if group not in GROUPS:
        raise ServiceError("Unknown grouping.", details={"field": "group_by", "allowed": GROUPS})
    if sort_by is not None:
        if sort_by not in SORTS:
            raise ServiceError("Unknown sort order.", details={"field": "sort_by", "allowed": SORTS})
        if group in ("none", "month"):
            raise ServiceError("This grouping cannot be sorted.", details={"field": "sort_by"})
        if sort_by == "quantity" and group not in PRODUCT_GROUPS:
            raise ServiceError("Quantities can only be compared by product.", details={"field": "sort_by"})
        if sort_by == "avg_cost_change_pct" and (earlier is None or group not in PRODUCT_GROUPS):
            raise ServiceError(
                "Sorting by cost change needs a comparison, grouped by product.", details={"field": "sort_by"}
            )
    if view == "outstanding":
        if earlier is not None:
            raise ServiceError("Outstanding orders are as of now and cannot be compared.", details={"field": "compare"})
        if group == "month":
            raise ServiceError("Outstanding orders cannot be grouped by month.", details={"field": "group_by"})


def _keys(group, supplier, product, day):
    return {
        "none": {}, "supplier": {"supplier": F(supplier)}, "product": {"item": F(product)},
        "supplier_product": {"supplier": F(supplier), "item": F(product)}, "month": {"month": TruncMonth(day)},
    }[group]


def _names(group, keys):
    suppliers = Supplier.objects.in_bulk({k[0] for k in keys}) if group in ("supplier", "supplier_product") else {}
    index = 1 if group == "supplier_product" else 0
    products = (
        Product.objects.select_related("unit").in_bulk({k[index] for k in keys}) if group in PRODUCT_GROUPS else {}
    )
    result = {}
    for key in keys:
        columns = {}
        if group in ("supplier", "supplier_product"):
            columns.update(supplier_id=key[0], supplier_name=suppliers[key[0]].name)
        if group in PRODUCT_GROUPS:
            product = products[key[index]]
            columns.update(product_id=product.id, name=product.name, unit=product.unit.name)
        if group == "month":
            columns["month_start"] = key[0]
        result[key] = columns
    return result


def _received(period, group, supplier_id, product_ids):
    """{key tuple: value, quantity, receipts, zero cost units} from posted deliveries."""
    lines = GoodsReceiptLine.objects.filter(
        receipt__status=GoodsReceipt.POSTED, receipt__kind__in=PURCHASE_KINDS,
        receipt__business_date__range=(period.start, period.end),
    )
    if supplier_id is not None:
        lines = lines.filter(receipt__supplier_id=supplier_id)
    if product_ids is not None:
        lines = lines.filter(product_id__in=product_ids)
    names = _keys(group, "receipt__supplier_id", "product_id", "receipt__business_date")
    totals = {
        "value": _money(F("qty") * F("unit_cost")), "quantity": Sum("qty"),
        "receipts": Count("receipt_id", distinct=True), "zero": Sum("qty", filter=Q(unit_cost=0)),
    }
    if not names:
        rows = [lines.aggregate(**totals)]
    else:
        rows = lines.values(**names).annotate(**totals).order_by()
    return {
        tuple(row[name] for name in names): {key: row[key] or ZERO for key in totals} for row in rows
    }


def report(period, view="received", earlier=None, group="none", supplier_id=None, product_ids=None,
           sort_by=None, descending=True):
    single = product_ids is not None and len(product_ids) == 1
    _check(view, group, sort_by, earlier, single)
    if view == "outstanding":
        return _outstanding(group, supplier_id, product_ids, sort_by, descending)
    first = first_purchase_date()
    coverage = periods.coverage(period, first)
    earlier_coverage = None if earlier is None else periods.coverage(earlier, first)
    # Quantities and unit costs mean something only when one product is in each row.
    with_quantity = group in PRODUCT_GROUPS or single
    empty = {"value": ZERO, "quantity": ZERO, "receipts": ZERO, "zero": ZERO}

    now = _received(period, "none", supplier_id, product_ids)[()]
    recorded = coverage != periods.NOT_RECORDED
    totals = {"purchase_value": {"value": now["value"] if recorded else None},
              "receipts": {"value": int(now["receipts"]) if recorded else None}}
    if earlier is not None:
        before = _received(earlier, "none", supplier_id, product_ids)[()]
        totals = {
            "purchase_value": calc.change(now["value"], before["value"], coverage, earlier_coverage),
            "receipts": calc.change(int(now["receipts"]), int(before["receipts"]), coverage, earlier_coverage),
        }

    items = []
    if group != "none" and recorded:
        current = _received(period, group, supplier_id, product_ids)
        comparable = earlier is not None and group != "month"
        previous = {}
        if comparable and earlier_coverage != periods.NOT_RECORDED:
            previous = _received(earlier, group, supplier_id, product_ids)
        keys = sorted(set(current) | set(previous))
        names = _names(group, keys)
        for key in keys:
            figures = current.get(key, empty)
            row = {**names[key], "purchase_value": figures["value"], "receipts": int(figures["receipts"]),
                   "share_pct": calc.share(figures["value"], now["value"])}
            if with_quantity:
                row["quantity"] = figures["quantity"]
                row["avg_unit_cost"] = calc.ratio(figures["value"], figures["quantity"], "0.0001")
            if comparable:
                old = previous.get(key, empty)
                changed = calc.change(figures["value"], old["value"], coverage, earlier_coverage)
                if earlier_coverage != periods.NOT_RECORDED:
                    row["previous_purchase_value"] = old["value"]
                row.update(change=changed["change"], change_pct=changed["change_pct"],
                           change_note=changed["change_note"])
                if with_quantity:
                    old_cost = calc.ratio(old["value"], old["quantity"], "0.0001")
                    row["previous_avg_unit_cost"] = old_cost
                    cost = calc.change(row["avg_unit_cost"], old_cost)
                    row["avg_cost_change_pct"] = cost["change_pct"]
            items.append(row)
        if group != "month":
            field = {None: "purchase_value", "value": "purchase_value"}.get(sort_by, sort_by)
            items.sort(key=lambda r: (r.get("supplier_name", ""), r.get("name", "")))
            items = calc.ranked(items, field, descending)

    notes = [
        "Opening stock is not counted as a purchase.",
        "Reversing a delivery later removes it from the day it was received.",
        COST_NOTE,
    ]
    if earlier is not None and group == "month":
        notes.append("The comparison applies to the totals, not to each month.")
    estimates = []
    if now["zero"]:
        estimates.append(f"{calc.text(now['zero'], 'quantity')} units were received with no cost recorded.")
    return {
        "coverage": coverage, "first_recorded": first, "totals": totals, "items": items,
        "series": group == "month", "notes": notes, "estimates": estimates,
    }


def _outstanding(group, supplier_id, product_ids, sort_by, descending):
    lines = POLine.objects.filter(
        purchase_order__status__in=PurchaseOrder.OUTSTANDING, received_qty__lt=F("ordered_qty")
    )
    if supplier_id is not None:
        lines = lines.filter(purchase_order__supplier_id=supplier_id)
    if product_ids is not None:
        lines = lines.filter(product_id__in=product_ids)
    totals = {
        "value": _money((F("ordered_qty") - F("received_qty")) * F("unit_cost")),
        "quantity": Sum(F("ordered_qty") - F("received_qty")),
        "orders": Count("purchase_order_id", distinct=True),
    }
    overall = lines.aggregate(**totals)
    by_status = [
        {"status": row["purchase_order__status"], "orders": row["orders"], "outstanding_value": row["value"]}
        for row in lines.values("purchase_order__status").annotate(**totals).order_by("purchase_order__status")
    ]
    items = []
    names = _keys(group, "purchase_order__supplier_id", "product_id", "purchase_order__approved_at")
    if names:
        rows = {tuple(row[n] for n in names): row for row in lines.values(**names).annotate(**totals).order_by()}
        described = _names(group, list(rows))
        for key, figures in rows.items():
            row = {**described[key], "outstanding_value": figures["value"], "orders": figures["orders"],
                   "share_pct": calc.share(figures["value"], overall["value"] or ZERO)}
            if group in PRODUCT_GROUPS or (product_ids is not None and len(product_ids) == 1):
                row["quantity"] = figures["quantity"]
            items.append(row)
        items.sort(key=lambda r: (r.get("supplier_name", ""), r.get("name", "")))
        items = calc.ranked(items, "quantity" if sort_by == "quantity" else "outstanding_value", descending)
    notes = [
        "Outstanding orders are as of now; the chosen period does not apply.",
        "Draft, closed, cancelled and fully received orders are not included. Approved orders may not "
        "have been sent yet.",
        COST_NOTE,
    ]
    return {
        "coverage": periods.COMPLETE, "first_recorded": None, "as_of_now": True,
        "totals": {"outstanding_value": {"value": overall["value"] or ZERO},
                   "orders": {"value": overall["orders"]}},
        "items": items, "by_status": by_status, "notes": notes, "estimates": [],
    }

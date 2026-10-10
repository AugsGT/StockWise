"""Purchase order lifecycle. Nothing is ever sent to a supplier by this system."""

from django.db import transaction

from apps.accounts.roles import require
from apps.audit.services import record
from apps.catalog.models import Product
from apps.core import clock, idempotency, numbers, values
from apps.core.errors import Conflict, ServiceError, get_or_404
from apps.procurement.models import POLine, PurchaseOrder
from apps.suppliers.models import Supplier, SupplierProduct

MAX_LINES = 200
LINE_FIELDS = {"product_id", "qty", "unit_cost"}


def clean_lines(lines):
    if not isinstance(lines, list) or len(lines) > MAX_LINES:
        raise ServiceError(f"An order has at most {MAX_LINES} lines.")
    cleaned = []
    for line in lines:
        if not isinstance(line, dict) or set(line) - LINE_FIELDS:
            raise ServiceError("An order line has unknown fields.")
        cleaned.append({name: str(line.get(name) if line.get(name) is not None else "").strip()
                        for name in sorted(LINE_FIELDS)})
    return cleaned


def priced_lines(supplier, lines):
    """Validates order lines. Cost defaults to the supplier's price, then the product's."""
    if not lines:
        raise ServiceError("Add at least one line.")
    ids = [values.parse_int(line["product_id"], "product") for line in lines]
    if len(set(ids)) != len(ids):
        raise ServiceError("List each product only once.")
    products = {p.id: p for p in Product.objects.select_related("unit").filter(id__in=ids)}
    links = {
        link.product_id: link
        for link in SupplierProduct.objects.filter(supplier=supplier, product_id__in=ids)
    }
    result = []
    for product_id, line in zip(ids, lines):
        product = products.get(product_id)
        if product is None:
            raise ServiceError("Product not found.")
        if product.status != Product.ACTIVE:
            raise ServiceError(f"{product.name} is not active and cannot be reordered.")
        link = links.get(product_id)
        default_cost = link.unit_cost if link else product.default_cost
        cost = line["unit_cost"] if line["unit_cost"] != "" else default_cost
        result.append({
            "product": product,
            "ordered_qty": values.quantity_for(product, line["qty"]),
            "unit_cost": values.parse_decimal(cost, "unit cost", 4, minimum=0),
        })
    return result


@transaction.atomic
def create_order(actor, *, supplier_id, lines, note="", idempotency_key, origin="MANUAL"):
    require(actor, "po.manage")
    requested = clean_lines(lines)
    note = values.text(note, "note", 500)
    digest = idempotency.request_hash(
        {"supplier": str(supplier_id), "lines": requested, "note": note, "origin": origin}
    )
    earlier = idempotency.find_replay(
        PurchaseOrder, "purchase_order", idempotency_key, digest, actor, "created_by"
    )
    if earlier:
        return earlier
    supplier = get_or_404(Supplier.objects, id=values.parse_int(supplier_id, "supplier"))
    if not supplier.is_active:
        raise ServiceError(f"{supplier.name} is inactive.")
    checked = priced_lines(supplier, requested)
    order = PurchaseOrder.objects.create(
        number=numbers.next_number("PO"), supplier=supplier, origin=origin, note=note,
        created_by=actor, created_at=clock.now(), idempotency_key=idempotency_key, request_hash=digest,
    )
    for line in checked:
        POLine.objects.create(purchase_order=order, **line)
    record(actor, "po.created", order,
           after={"number": order.number, "supplier": supplier.id, "lines": len(checked), "origin": origin})
    return order


def _locked_order(order_id, version=None):
    order = get_or_404(PurchaseOrder.objects.select_for_update(no_key=True), id=order_id)
    if version is not None and values.parse_int(version, "version") != order.version:
        raise Conflict(
            "Someone else changed this order. Reload it and check again.", code="STALE_VERSION",
            details={"version": order.version},
        )
    return order


def _expect(order, *statuses):
    if order.status not in statuses:
        raise Conflict(f"Order {order.number} is {order.status}; this action is not allowed.")


def _change(actor, order, status, action, reason="", **fields):
    before = order.status
    order.status = status
    for name, value in fields.items():
        setattr(order, name, value)
    order.version += 1
    order.save()
    record(actor, action, order, reason=reason, before={"status": before}, after={"status": status})
    return order


@transaction.atomic
def update_order(actor, order_id, *, version, lines, note=""):
    require(actor, "po.manage")
    requested = clean_lines(lines)
    order = _locked_order(order_id, values.parse_int(version, "version"))
    _expect(order, PurchaseOrder.DRAFT)
    checked = priced_lines(order.supplier, requested)
    before = [[line.product_id, line.ordered_qty, line.unit_cost] for line in order.lines.all()]
    existing = {line.product_id: line for line in order.lines.all()}
    for fields in checked:
        line = existing.pop(fields["product"].id, None) or POLine(purchase_order=order)
        for name, value in fields.items():
            setattr(line, name, value)
        line.save()
    for line in existing.values():
        line.delete()
    order.note = values.text(note, "note", 500)
    order.version += 1
    order.save()
    after = [[f["product"].id, f["ordered_qty"], f["unit_cost"]] for f in checked]
    record(actor, "po.updated", order, before={"lines": before}, after={"lines": after})
    return order


@transaction.atomic
def approve(actor, order_id, version):
    require(actor, "po.approve")
    order = _locked_order(order_id, values.parse_int(version, "version"))
    _expect(order, PurchaseOrder.DRAFT)
    if not order.lines.exists():
        raise ServiceError("An order needs at least one line before approval.")
    return _change(actor, order, PurchaseOrder.APPROVED, "po.approved",
                   approved_by=actor, approved_at=clock.now())


@transaction.atomic
def reopen(actor, order_id):
    require(actor, "po.approve")
    order = _locked_order(order_id)
    _expect(order, PurchaseOrder.APPROVED)
    return _change(actor, order, PurchaseOrder.DRAFT, "po.reopened", approved_by=None, approved_at=None)


@transaction.atomic
def mark_submitted(actor, order_id, expected_date):
    """Records that a manager sent the order outside the system."""
    require(actor, "po.approve")
    expected = values.parse_date(expected_date, "expected date", required=True)
    if expected < clock.today():
        raise ServiceError("The expected date cannot be in the past.")
    order = _locked_order(order_id)
    _expect(order, PurchaseOrder.APPROVED)
    return _change(actor, order, PurchaseOrder.SUBMITTED, "po.submitted",
                   submitted_at=clock.now(), expected_date=expected)


@transaction.atomic
def confirm(actor, order_id, expected_date=None):
    require(actor, "po.approve")
    expected = values.parse_date(expected_date, "expected date")
    order = _locked_order(order_id)
    _expect(order, PurchaseOrder.SUBMITTED)
    return _change(actor, order, PurchaseOrder.CONFIRMED, "po.confirmed",
                   confirmed_at=clock.now(), expected_date=expected or order.expected_date)


@transaction.atomic
def cancel(actor, order_id, reason):
    require(actor, "po.approve")
    reason = values.text(reason, "reason", 300, required=True)
    order = _locked_order(order_id)
    _expect(order, PurchaseOrder.DRAFT, PurchaseOrder.APPROVED, PurchaseOrder.SUBMITTED, PurchaseOrder.CONFIRMED)
    if order.receipts.filter(status="POSTED").exists():
        raise Conflict("Goods have been received on this order; close it instead.")
    return _change(actor, order, PurchaseOrder.CANCELLED, "po.cancelled", reason,
                   closed_at=clock.now(), close_reason=reason)


@transaction.atomic
def close(actor, order_id, reason=""):
    require(actor, "po.approve")
    order = _locked_order(order_id)
    _expect(order, PurchaseOrder.PARTIALLY_RECEIVED, PurchaseOrder.RECEIVED)
    short = order.status == PurchaseOrder.PARTIALLY_RECEIVED
    reason = values.text(reason, "reason", 300, required=short)
    return _change(actor, order, PurchaseOrder.CLOSED, "po.closed", reason,
                   closed_at=clock.now(), close_reason=reason)

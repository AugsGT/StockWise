"""Receiving goods (with or without a purchase order) and reversing a receipt."""

from django.db import IntegrityError, transaction

from apps.accounts.roles import require
from apps.audit.services import record
from apps.core import clock, config_values, idempotency, numbers, values
from apps.core.errors import Conflict, ServiceError, get_or_404
from apps.inventory import ledger
from apps.inventory.models import Batch, GoodsReceipt, GoodsReceiptLine
from apps.inventory.services import needs_approval
from apps.procurement.models import PurchaseOrder
from apps.stocktake.models import StocktakeLine, StocktakeSession
from apps.suppliers.models import Supplier

MAX_LINES = 200
LINE_FIELDS = {"product_id", "po_line_id", "qty", "unit_cost", "batch_number", "expiry_date", "mfg_date"}


def refresh_order_status(actor, order):
    """Sets a received order's status from what its lines have received."""
    lines = list(order.lines.all())
    previous = order.status
    if all(line.received_qty >= line.ordered_qty for line in lines):
        order.status = PurchaseOrder.RECEIVED
    elif any(line.received_qty > 0 for line in lines):
        order.status = PurchaseOrder.PARTIALLY_RECEIVED
    elif order.confirmed_at:
        order.status = PurchaseOrder.CONFIRMED
    elif order.submitted_at:
        order.status = PurchaseOrder.SUBMITTED
    else:
        order.status = PurchaseOrder.APPROVED
    if order.status != previous:
        order.closed_at, order.close_reason = None, ""
        order.version += 1
        record(actor, "po.status_changed", order, before={"status": previous}, after={"status": order.status})
    order.save()


def _clean_request(data):
    """Checks the shape of the request and returns it in a standard form."""
    kind = values.choice(data.get("kind"), "kind", ["PO", "DIRECT", "OPENING"])
    lines = data.get("lines")
    if not isinstance(lines, list) or not lines:
        raise ServiceError("Add at least one line.")
    if len(lines) > MAX_LINES:
        raise ServiceError(f"A receipt may have at most {MAX_LINES} lines.")
    for line in lines:
        if not isinstance(line, dict) or set(line) - LINE_FIELDS:
            raise ServiceError("A receipt line has unknown fields.")
    # Delivery references are compared ignoring case and surrounding spaces.
    reference = values.text(data.get("supplier_ref"), "delivery reference", 80, required=kind != "OPENING").upper()
    return {
        "kind": kind,
        "supplier_id": values.parse_int(data.get("supplier_id"), "supplier", required=kind == "DIRECT"),
        "purchase_order_id": values.parse_int(data.get("purchase_order_id"), "purchase order", required=kind == "PO"),
        "supplier_ref": reference,
        "note": values.text(data.get("note"), "note", 300),
        "lines": [{name: str(line.get(name) or "").strip() for name in sorted(LINE_FIELDS)} for line in lines],
    }


def _check_line(number, line, product):
    """Returns the validated values of one line."""
    label = f"Line {number} ({product.name})"
    today = clock.today()
    try:
        cleaned = {
            "qty": values.quantity_for(product, line["qty"]),
            "unit_cost": values.parse_decimal(line["unit_cost"], "unit cost", 4, minimum=0),
            "batch_number": values.text(line["batch_number"], "batch number", 60, required=True),
            "expiry_date": values.parse_date(line["expiry_date"], "expiry date", required=product.tracks_expiry),
            "mfg_date": values.parse_date(line["mfg_date"], "manufacture date"),
        }
    except ServiceError as error:
        raise ServiceError(f"{label}: {error.message}", details={"line": number, **error.details})
    expiry, made = cleaned["expiry_date"], cleaned["mfg_date"]
    if expiry and expiry < today:
        raise ServiceError(f"{label}: the goods have already expired.", details={"line": number})
    if made and (made > today or (expiry and made > expiry)):
        raise ServiceError(f"{label}: the manufacture date is not valid.", details={"line": number})
    return cleaned


@transaction.atomic
def post_receipt(actor, data, idempotency_key):
    require(actor, "receipt.post")
    request = _clean_request(data)
    digest = idempotency.request_hash(request)
    earlier = idempotency.find_replay(GoodsReceipt, "receipt", idempotency_key, digest, actor, "received_by")
    if earlier:
        return earlier

    kind = request["kind"]
    order, order_lines = None, {}
    if kind == "PO":
        order = get_or_404(
            PurchaseOrder.objects.select_for_update(no_key=True), id=request["purchase_order_id"]
        )
        if order.status not in PurchaseOrder.OUTSTANDING:
            raise Conflict(f"Order {order.number} is {order.status} and cannot be received.")
        if request["supplier_id"] and request["supplier_id"] != order.supplier_id:
            raise ServiceError("The supplier does not match the order.")
        order_lines = {line.id: line for line in order.lines.all()}
        supplier = order.supplier
    else:
        # Receiving without an order, including opening stock, is a manager's task.
        if not actor.can("receipt.override"):
            raise needs_approval("Only a manager can receive goods without a purchase order.")
        supplier_id = request["supplier_id"]
        supplier = get_or_404(Supplier.objects, id=supplier_id) if supplier_id else None

    reference = request["supplier_ref"]
    if supplier and reference:
        _reject_duplicate_reference(supplier, reference)

    product_ids = []
    for number, line in enumerate(request["lines"], start=1):
        if kind == "PO":
            order_line = order_lines.get(values.parse_int(line["po_line_id"], "order line"))
            if order_line is None:
                raise ServiceError(f"Line {number} is not on order {order.number}.")
            if line["product_id"] and values.parse_int(line["product_id"], "product") != order_line.product_id:
                raise ServiceError(f"Line {number}: the product does not match the order line.")
            line["product_id"] = str(order_line.product_id)
        elif line["po_line_id"]:
            raise ServiceError("Order lines can only be received against their order.")
        product_ids.append(values.parse_int(line["product_id"], "product"))
    products = ledger.lock_products(product_ids)

    checked = []
    overrides = []
    arriving = {}
    for number, (line, product_id) in enumerate(zip(request["lines"], product_ids), start=1):
        product = products[product_id]
        cleaned = _check_line(number, line, product)
        cleaned["product"] = product
        cleaned["po_line"] = order_lines[int(line["po_line_id"])] if kind == "PO" else None
        if cleaned["expiry_date"] and (cleaned["expiry_date"] - clock.today()).days < product.min_shelf_life_days:
            overrides.append(("short_dated", number))
            if not actor.can("receipt.override"):
                raise needs_approval(f"Line {number}: shelf life is below the minimum. A manager must receive it.")
        if cleaned["po_line"]:
            arriving[cleaned["po_line"].id] = arriving.get(cleaned["po_line"].id, 0) + cleaned["qty"]
            if cleaned["unit_cost"] != cleaned["po_line"].unit_cost:
                overrides.append(("cost_differs", number))
        checked.append(cleaned)

    tolerance = 1 + config_values.get("over_receipt_tolerance_percent") / 100
    for line_id, quantity in arriving.items():
        order_line = order_lines[line_id]
        total = order_line.received_qty + quantity
        if total > order_line.ordered_qty * tolerance:
            overrides.append(("over_receipt", line_id))
            if not actor.can("receipt.override"):
                raise needs_approval(
                    f"{products[order_line.product_id].name}: more than ordered. A manager must receive it."
                )

    try:
        with transaction.atomic():
            receipt = GoodsReceipt.objects.create(
                number=numbers.next_number("GR"),
                supplier=supplier,
                purchase_order=order,
                supplier_ref=reference,
                kind=kind,
                note=request["note"],
                received_at=clock.now(),
                business_date=clock.today(),
                received_by=actor,
                idempotency_key=idempotency_key,
                request_hash=digest,
            )
    except IntegrityError:
        # Another receipt with this reference was committed at the same moment.
        _reject_duplicate_reference(supplier, reference)
        raise

    movement_type = "OPENING" if kind == "OPENING" else "RECEIPT"
    for cleaned in checked:
        receipt_line = GoodsReceiptLine.objects.create(
            receipt=receipt, po_line=cleaned["po_line"], product=cleaned["product"], qty=cleaned["qty"],
            unit_cost=cleaned["unit_cost"], batch_number=cleaned["batch_number"],
            mfg_date=cleaned["mfg_date"], expiry_date=cleaned["expiry_date"],
        )
        batch = ledger.new_batch(
            product=cleaned["product"], supplier=supplier, receipt_line=receipt_line,
            batch_number=cleaned["batch_number"], mfg_date=cleaned["mfg_date"],
            expiry_date=cleaned["expiry_date"], received_at=receipt.received_at,
            unit_cost=cleaned["unit_cost"], qty_received=cleaned["qty"],
        )
        ledger.post_movement(batch, movement_type, cleaned["qty"], actor, receipt_line=receipt_line)

    if order:
        for line_id, quantity in arriving.items():
            order_lines[line_id].received_qty += quantity
            order_lines[line_id].save(update_fields=["received_qty"])
        # Goods arriving prove the order was sent.
        order.submitted_at = order.submitted_at or receipt.received_at
        refresh_order_status(actor, order)

    record(actor, "receipt.posted", receipt,
           after={"number": receipt.number, "kind": kind, "lines": len(checked)})
    if overrides:
        record(actor, "receipt.override", receipt, after={"overrides": overrides})
    return receipt


def _reject_duplicate_reference(supplier, reference):
    existing = GoodsReceipt.objects.filter(supplier=supplier, supplier_ref=reference, status="POSTED").first()
    if existing:
        raise Conflict(
            f"Delivery {reference} from {supplier.name} was already received as {existing.number}.",
            code="DUPLICATE_RECEIPT",
            details={"receipt_id": existing.id, "number": existing.number},
        )


def reverse_receipt(actor, receipt_id, reason):
    """Reverses a wrongly entered receipt as a whole, if none of its stock was touched."""
    require(actor, "receipt.reverse")
    reason = values.text(reason, "reason", 300, required=True)
    try:
        return _reverse(actor, receipt_id, reason)
    except Conflict as error:
        if error.code == "RECEIPT_ALREADY_CONSUMED":
            # Logged outside the rolled-back transaction.
            receipt = GoodsReceipt.objects.get(id=receipt_id)
            record(actor, "receipt.reversal_rejected", receipt, after=error.details, reason=reason)
        raise


@transaction.atomic
def _reverse(actor, receipt_id, reason):
    receipt = get_or_404(GoodsReceipt.objects.select_for_update(no_key=True), id=receipt_id)
    if receipt.status != GoodsReceipt.POSTED:
        raise Conflict(f"Receipt {receipt.number} is already reversed.")
    order = None
    if receipt.purchase_order_id:
        order = PurchaseOrder.objects.select_for_update(no_key=True).get(id=receipt.purchase_order_id)
    lines = list(receipt.lines.all())
    ledger.lock_products([line.product_id for line in lines])
    batch_ids = list(Batch.objects.filter(receipt_line__in=lines).values_list("id", flat=True))
    batches = ledger.lock_batches(batch_ids)

    used = []
    for batch in batches.values():
        # An unchanged balance is not enough: any later movement disqualifies the receipt.
        later = list(batch.movements.values_list("movement_type", flat=True))[1:]
        if later:
            used.append({"batch_id": batch.id, "batch_number": batch.batch_number, "movements": later})
    if used:
        names = ", ".join(item["batch_number"] for item in used)
        raise Conflict(
            f"Stock from batch {names} has already moved. Correct it with a stock adjustment instead.",
            code="RECEIPT_ALREADY_CONSUMED",
            details={"batches": used},
        )
    open_counts = StocktakeLine.objects.filter(
        batch_id__in=batch_ids, session__status__in=StocktakeSession.ACTIVE
    )
    if open_counts.exists():
        raise Conflict("An open stocktake covers this receipt. Finish or cancel it first.")

    for batch in batches.values():
        ledger.post_movement(
            batch, "RECEIPT_REVERSAL", -batch.qty_received, actor, receipt_line=batch.receipt_line
        )
        batch.alerts.filter(status="OPEN").update(status="CLOSED", note="Receipt reversed.")
    receipt.status = GoodsReceipt.REVERSED
    receipt.reversed_by = actor
    receipt.reversed_at = clock.now()
    receipt.reverse_reason = reason
    receipt.save(update_fields=["status", "reversed_by", "reversed_at", "reverse_reason"])
    if order:
        order_lines = {line.id: line for line in order.lines.all()}
        for line in lines:
            order_lines[line.po_line_id].received_qty -= line.qty
        for order_line in order_lines.values():
            order_line.save(update_fields=["received_qty"])
        refresh_order_status(actor, order)
    record(actor, "receipt.reversed", receipt, reason=reason, after={"number": receipt.number})
    return receipt

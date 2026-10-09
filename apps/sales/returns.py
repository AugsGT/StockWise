"""Customer returns, linked to the batches that were sold."""

from django.db import transaction

from apps.accounts.roles import require
from apps.audit.services import record
from apps.core import clock, config_values, idempotency, numbers, values
from apps.core.errors import Conflict, ServiceError, get_or_404
from apps.inventory import ledger
from apps.inventory.models import Batch
from apps.inventory.services import needs_approval, write_wastage
from apps.sales import pricing
from apps.sales.models import Payment, Sale, SaleAllocation, SaleReturn, SaleReturnLine

LINE_FIELDS = {"sale_line_id", "allocation_id", "qty", "disposition", "intact", "note"}


def returnable(sale):
    """{allocation_id: quantity not yet returned}."""
    result = {}
    allocations = SaleAllocation.objects.filter(sale_line__sale=sale).prefetch_related("return_lines")
    for allocation in allocations:
        result[allocation.id] = allocation.qty - sum((r.qty for r in allocation.return_lines.all()), values.ZERO)
    return result


def _clean(lines):
    if not isinstance(lines, list) or not lines or len(lines) > 200:
        raise ServiceError("Choose what is being returned.")
    cleaned = []
    for item in lines:
        if not isinstance(item, dict) or set(item) - LINE_FIELDS:
            raise ServiceError("A return line has unknown fields.")
        cleaned.append({
            "sale_line_id": str(item.get("sale_line_id") or "").strip(),
            "allocation_id": str(item.get("allocation_id") or "").strip(),
            "qty": str(item.get("qty") or "").strip(),
            "disposition": str(item.get("disposition") or "").strip().upper(),
            "intact": item.get("intact") in (True, "true", "on", "1"),
            "note": str(item.get("note") or "").strip(),
        })
    return cleaned


def _split(sale_line, allocation_id, quantity, left):
    """Chooses the batches a returned quantity goes against: the earliest expiry first,
    so remaining shelf life is never overstated."""
    allocations = sorted(
        sale_line.allocations.all(),
        key=lambda a: (a.batch.expiry_date is None, a.batch.expiry_date or clock.today(), a.id),
    )
    if allocation_id:
        allocations = [a for a in allocations if a.id == allocation_id]
        if not allocations:
            raise ServiceError("That batch was not sold on this line.")
    parts, remaining = [], quantity
    for allocation in allocations:
        take = min(left[allocation.id], remaining)
        if take > 0:
            parts.append((allocation, take))
            left[allocation.id] -= take
            remaining -= take
    if remaining > 0:
        raise Conflict(
            f"Only {quantity - remaining} of {sale_line.product.name} can still be returned.",
            code="RETURN_EXCEEDS_SOLD",
            details={"sale_line_id": sale_line.id, "returnable": str(quantity - remaining)},
        )
    return parts


@transaction.atomic
def create_return(actor, sale_id, *, lines, reason, refund_method, idempotency_key, refund_reference=""):
    require(actor, "sales.return")
    requested = _clean(lines)
    reason = values.text(reason, "reason", 300, required=True)
    refund_method = str(refund_method or "").upper()
    refund_reference = values.text(refund_reference, "refund reference", 60)
    digest = idempotency.request_hash({
        "sale": str(sale_id), "lines": requested, "reason": reason,
        "method": refund_method, "reference": refund_reference,
    })
    earlier = idempotency.find_replay(SaleReturn, "return", idempotency_key, digest, actor, "processed_by")
    if earlier:
        return earlier
    values.choice(refund_method, "refund method", Payment.METHODS)

    # Locking the sale serialises all its returns and its cancellation.
    sale = get_or_404(Sale.objects.select_for_update(no_key=True), id=sale_id)
    if sale.status != Sale.COMPLETED:
        raise Conflict("A cancelled sale cannot have returns.")
    sale_lines = {
        line.id: line
        for line in sale.lines.select_related("product__unit").prefetch_related("allocations__batch")
    }
    products = ledger.lock_products([line.product_id for line in sale_lines.values()])
    batches = ledger.lock_batches(
        [a.batch_id for line in sale_lines.values() for a in line.allocations.all()]
    )
    left = returnable(sale)
    totals = {}
    for previous in SaleReturnLine.objects.filter(sale_return__sale=sale).select_related("allocation"):
        quantity, amount = totals.get(previous.allocation.sale_line_id, (values.ZERO, values.ZERO))
        totals[previous.allocation.sale_line_id] = (quantity + previous.qty, amount + previous.refund_amount)

    today = clock.today()
    planned = []
    for item in requested:
        sale_line = sale_lines.get(values.parse_int(item["sale_line_id"], "sale line"))
        if sale_line is None:
            raise ServiceError("That line is not part of this sale.")
        product = products[sale_line.product_id]
        quantity = values.quantity_for(product, item["qty"])
        disposition = values.choice(item["disposition"], "disposition", SaleReturnLine.DISPOSITIONS)
        note = values.text(item["note"], "condition note", 300)
        allocation_id = values.parse_int(item["allocation_id"], "batch", required=False)
        for allocation, part in _split(sale_line, allocation_id, quantity, left):
            batch = batches[allocation.batch_id]
            if disposition == SaleReturnLine.RESTOCK:
                if not product.restock_returns:
                    raise Conflict(f"{product.name} may not be put back on sale after a return.")
                if not item["intact"]:
                    raise ServiceError("Confirm the item is intact before restocking it.")
                if batch.expiry_date and batch.expiry_date < today:
                    raise Conflict(f"Batch {batch.batch_number} has expired and cannot be restocked.")
            done_qty, done_amount = totals.get(sale_line.id, (values.ZERO, values.ZERO))
            amount = pricing.refund_amount(sale_line.line_total, sale_line.qty, done_qty, done_amount, part)
            totals[sale_line.id] = (done_qty + part, done_amount + amount)
            planned.append({
                "allocation": allocation, "batch": batch, "qty": part, "disposition": disposition,
                "refund_amount": amount, "condition_note": note,
            })

    refund_total = sum((p["refund_amount"] for p in planned), values.ZERO)
    reasons = []
    if (today - sale.business_date).days > config_values.get("return_window_days"):
        reasons.append("outside the return window")
    if refund_total > config_values.get("cashier_return_limit"):
        reasons.append("above the cashier limit")
    if reasons and not actor.can("sales.return_override"):
        raise needs_approval(f"This return is {' and '.join(reasons)}. A manager must process it.")

    sale_return = SaleReturn.objects.create(
        number=numbers.next_number("R"), sale=sale, processed_by=actor,
        approved_by=actor if reasons else None, reason=reason, returned_at=clock.now(),
        business_date=today, refund_total=refund_total, idempotency_key=idempotency_key, request_hash=digest,
    )
    for index, item in enumerate(planned, start=1):
        batch = item.pop("batch")
        target = batch
        if item["disposition"] == SaleReturnLine.QUARANTINE:
            target = ledger.new_batch(
                product_id=batch.product_id, supplier_id=batch.supplier_id, parent_batch=batch,
                batch_number=f"{batch.batch_number[:40]}-{sale_return.number}-{index}",
                mfg_date=batch.mfg_date, expiry_date=batch.expiry_date, received_at=clock.now(),
                unit_cost=batch.unit_cost, qty_received=item["qty"], hold_status=Batch.QUARANTINED,
            )
        return_line = SaleReturnLine.objects.create(sale_return=sale_return, target_batch=target, **item)
        ledger.post_movement(target, "RETURN", item["qty"], actor, return_line=return_line)
        if item["disposition"] == SaleReturnLine.DISPOSE:
            write_wastage(
                actor, target, item["qty"], "RETURN_DISPOSED", notes=item["condition_note"],
                approved_by=sale_return.approved_by, return_line=return_line,
                key=f"return-line:{return_line.id}", digest=digest,
            )
    if refund_total > 0:
        Payment.objects.create(
            sale=sale, sale_return=sale_return, direction=Payment.REFUND, method=refund_method,
            amount=refund_total, reference=refund_reference, created_at=clock.now(),
        )
    record(actor, "return.completed", sale_return, reason=reason,
           after={"sale": sale.receipt_number, "refund": refund_total})
    if reasons:
        record(actor, "return.override", sale_return, after={"because": reasons})
    return sale_return

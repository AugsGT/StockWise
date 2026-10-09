"""Stock changes made inside the store: wastage, adjustment and quarantine."""

from django.db import transaction

from apps.accounts.roles import require
from apps.audit.services import record
from apps.core import clock, config_values, idempotency, values
from apps.core.errors import Conflict, PermissionDenied, ServiceError
from apps.inventory import ledger
from apps.inventory.models import Batch, StockAdjustment, WastageRecord

# RETURN_DISPOSED is recorded only by the return service.
MANUAL_REASONS = [reason for reason in WastageRecord.REASONS if reason != "RETURN_DISPOSED"]


def needs_approval(message):
    return PermissionDenied(message, code="APPROVAL_REQUIRED")


def write_wastage(actor, batch, quantity, reason_code, *, notes="", approved_by=None, return_line=None,
                  key, digest):
    """Records a loss and removes the stock. `batch` must be locked. Used by returns too."""
    expired = batch.expiry_date is not None and batch.expiry_date < clock.today()
    kind = WastageRecord.EXPIRY if reason_code == "EXPIRED" else WastageRecord.WASTAGE
    if kind == WastageRecord.EXPIRY and not expired:
        raise ServiceError("This batch has not expired. Choose another reason.")
    record_row = WastageRecord.objects.create(
        batch=batch,
        qty=quantity,
        kind=kind,
        reason_code=reason_code,
        notes=notes,
        unit_cost=batch.unit_cost,
        recorded_by=actor,
        approved_by=approved_by,
        business_date=clock.today(),
        created_at=clock.now(),
        return_line=return_line,
        idempotency_key=key,
        request_hash=digest,
    )
    movement_type = "EXPIRY_DISPOSAL" if kind == WastageRecord.EXPIRY else "WASTAGE"
    ledger.post_movement(batch, movement_type, -quantity, actor, wastage=record_row)
    return record_row


@transaction.atomic
def record_wastage(actor, *, batch_id, qty, reason_code, notes="", idempotency_key):
    require(actor, "wastage.record")
    notes = values.text(notes, "notes", 300)
    digest = idempotency.request_hash(
        {"batch": str(batch_id), "qty": str(qty), "reason": reason_code, "notes": notes}
    )
    earlier = idempotency.find_replay(WastageRecord, "wastage", idempotency_key, digest, actor, "recorded_by")
    if earlier:
        return earlier
    values.choice(reason_code, "reason", MANUAL_REASONS)
    batch = ledger.lock_batch(values.parse_int(batch_id, "batch"))
    quantity = values.quantity_for(batch.product, qty)
    value = values.money(quantity * batch.unit_cost)
    approver = None
    if actor.can("wastage.approve"):
        approver = actor
    elif value > config_values.get("wastage_approval_limit"):
        raise needs_approval(f"A loss of {value} is above your limit. Ask a manager to record it.")
    row = write_wastage(
        actor, batch, quantity, reason_code, notes=notes, approved_by=approver,
        key=idempotency_key, digest=digest,
    )
    record(actor, "wastage.recorded", row, reason=reason_code,
           after={"batch": batch.id, "qty": quantity, "value": value})
    close_alerts_for_empty_batch(batch)
    return row


def close_alerts_for_empty_batch(batch):
    """An empty batch needs no further expiry decision."""
    if batch.qty_remaining == 0:
        batch.alerts.filter(status="OPEN").update(status="CLOSED", note="Batch has no stock left.")


@transaction.atomic
def adjust_stock(actor, *, batch_id, qty, reason, idempotency_key):
    """A manager's signed correction of one batch."""
    require(actor, "stock.adjust")
    reason = values.text(reason, "reason", 300, required=True)
    digest = idempotency.request_hash({"batch": str(batch_id), "qty": str(qty), "reason": reason})
    earlier = idempotency.find_replay(StockAdjustment, "adjustment", idempotency_key, digest, actor, "recorded_by")
    if earlier:
        return earlier
    batch = ledger.lock_batch(values.parse_int(batch_id, "batch"))
    quantity = values.parse_decimal(qty, "quantity", batch.product.unit.decimal_places)
    if quantity == 0:
        raise ServiceError("The quantity cannot be zero.")
    if batch.movements.filter(movement_type="RECEIPT_REVERSAL").exists():
        raise Conflict("This batch's receipt was reversed; it cannot be adjusted.")
    row = StockAdjustment.objects.create(
        batch=batch, qty=quantity, reason=reason, recorded_by=actor, business_date=clock.today(),
        created_at=clock.now(), idempotency_key=idempotency_key, request_hash=digest,
    )
    before = batch.qty_remaining
    ledger.post_movement(batch, "ADJUSTMENT", quantity, actor, adjustment=row)
    record(actor, "stock.adjusted", row, reason=reason,
           before={"batch": batch.id, "qty": before}, after={"qty": batch.qty_remaining})
    close_alerts_for_empty_batch(batch)
    return row


@transaction.atomic
def set_hold_status(actor, batch_id, status, reason):
    """Quarantines or releases a batch. No stock moves."""
    values.choice(status, "status", [Batch.AVAILABLE, Batch.QUARANTINED])
    require(actor, "batch.quarantine" if status == Batch.QUARANTINED else "batch.release")
    reason = values.text(reason, "reason", 300, required=True)
    batch = ledger.lock_batch(values.parse_int(batch_id, "batch"))
    if batch.hold_status == status:
        return batch
    before = batch.hold_status
    batch.hold_status = status
    batch.save(update_fields=["hold_status"])
    action = "batch.quarantined" if status == Batch.QUARANTINED else "batch.released"
    record(actor, action, batch, reason=reason, before={"status": before}, after={"status": status})
    return batch

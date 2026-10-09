"""First expired, first out."""

from decimal import Decimal

from django.db.models import F, Q

from apps.core.errors import Conflict
from apps.inventory.models import Batch

# Earliest expiry first, batches without expiry last, then oldest receipt.
ORDER = (F("expiry_date").asc(nulls_last=True), "received_at", "id")


def sellable(on_date):
    """Batches that may be sold on the date. A product is sellable on its expiry date."""
    return Batch.objects.filter(
        Q(expiry_date__isnull=True) | Q(expiry_date__gte=on_date),
        qty_remaining__gt=0,
        hold_status=Batch.AVAILABLE,
    )


def locked_sellable_batches(product_id, on_date):
    """Locks and returns the sellable batches in FEFO order. Lock the product first."""
    return list(sellable(on_date).select_for_update().filter(product_id=product_id).order_by(*ORDER))


def plan(batches, quantity):
    """Splits `quantity` over batches already in FEFO order: a list of (batch, quantity)."""
    remaining = Decimal(quantity)
    parts = []
    for batch in batches:
        if remaining <= 0:
            break
        take = min(batch.qty_remaining, remaining)
        if take > 0:
            parts.append((batch, take))
            remaining -= take
    if remaining > 0:
        available = Decimal(quantity) - remaining
        raise Conflict(
            "Not enough stock.",
            code="INSUFFICIENT_STOCK",
            details={"requested": str(quantity), "available": str(available)},
        )
    return parts

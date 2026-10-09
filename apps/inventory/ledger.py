"""The only code that changes batch balances.

Lock order everywhere: idempotency key, document, products (by id), batches.
"""

from apps.catalog.models import Product
from apps.core import clock
from apps.core.errors import Conflict, NotFound
from apps.inventory.models import Batch, StockMovement


def lock_products(product_ids):
    """Locks the products in id order and returns them as {id: product}."""
    wanted = set(product_ids)
    products = (
        Product.objects.select_for_update(no_key=True, of=("self",))
        .select_related("unit", "tax_rate")
        .filter(id__in=wanted)
        .order_by("id")
    )
    found = {product.id: product for product in products}
    if len(found) != len(wanted):
        raise NotFound("Product not found.")
    return found


def lock_batches(batch_ids):
    """Locks the batches and returns them as {id: batch}. Lock their products first."""
    batches = Batch.objects.select_for_update().filter(id__in=set(batch_ids)).order_by("id")
    return {batch.id: batch for batch in batches}


def lock_batch(batch_id):
    """Locks one batch's product, then the batch."""
    product_id = Batch.objects.filter(id=batch_id).values_list("product_id", flat=True).first()
    if product_id is None:
        raise NotFound("Batch not found.")
    product = lock_products([product_id])[product_id]
    batch = lock_batches([batch_id])[int(batch_id)]
    batch.product = product
    return batch


def new_batch(**fields):
    """Creates an empty batch. Its first movement must be posted in the same transaction."""
    return Batch.objects.create(qty_remaining=0, **fields)


def post_movement(batch, movement_type, quantity, actor, **source):
    """Writes one ledger row and updates the balance. `batch` must be locked or new."""
    balance = batch.qty_remaining + quantity
    if balance < 0:
        raise Conflict(
            f"Batch {batch.batch_number} holds only {batch.qty_remaining}.",
            code="INSUFFICIENT_STOCK",
            details={"batch_id": batch.id, "available": str(batch.qty_remaining)},
        )
    StockMovement.objects.create(
        batch=batch,
        product_id=batch.product_id,
        movement_type=movement_type,
        quantity=quantity,
        balance_after=balance,
        unit_cost=batch.unit_cost,
        occurred_at=clock.now(),
        business_date=clock.today(),
        actor=actor,
        **source,
    )
    batch.qty_remaining = balance
    batch.save(update_fields=["qty_remaining"])

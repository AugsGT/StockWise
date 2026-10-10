"""Counting stock and applying approved differences.

A difference is "counted minus the balance when the count was entered", applied to the
current balance at approval, so sales made in between are preserved.
"""

from django.db import transaction

from apps.accounts.roles import require
from apps.audit.services import record
from apps.catalog.models import Category, Product
from apps.core import clock, idempotency, values
from apps.core.errors import Conflict, ServiceError, get_or_404
from apps.inventory import ledger
from apps.inventory.models import Batch, StockMovement
from apps.stocktake.models import StocktakeLine, StocktakeSession


def category_ids(category):
    """The category and everything below it."""
    found = [category.id]
    frontier = [category.id]
    while frontier:
        frontier = list(
            Category.objects.filter(parent_id__in=frontier).exclude(id__in=found).values_list("id", flat=True)
        )
        found.extend(frontier)
    return found


def _scope_products(category):
    products = Product.objects.all()
    if category:
        products = products.filter(category_id__in=category_ids(category))
    return set(products.values_list("id", flat=True))


@transaction.atomic
def start(actor, name, category_id=None):
    require(actor, "stocktake.manage")
    name = values.text(name, "name", 100, required=True)
    category_id = values.parse_int(category_id, "category", required=False)
    category = get_or_404(Category.objects, id=category_id) if category_id else None
    # One start at a time, so two sessions cannot cover the same product.
    idempotency.lock("stocktake", "start")
    products = _scope_products(category)
    for other in StocktakeSession.objects.filter(status__in=StocktakeSession.ACTIVE).select_related("category"):
        if products & _scope_products(other.category):
            raise Conflict(f"Stocktake '{other.name}' already covers some of these products.")
    batches = list(Batch.objects.filter(product_id__in=products, qty_remaining__gt=0).order_by("product_id", "id"))
    if not batches:
        raise ServiceError("There is no stock to count in this scope.")
    session = StocktakeSession.objects.create(
        name=name, category=category, started_by=actor, started_at=clock.now()
    )
    StocktakeLine.objects.bulk_create([
        StocktakeLine(session=session, product_id=b.product_id, batch=b, expected_at_start=b.qty_remaining)
        for b in batches
    ])
    record(actor, "stocktake.started", session, after={"name": name, "lines": len(batches)})
    return session


def _locked_session(session_id):
    return get_or_404(StocktakeSession.objects.select_for_update(no_key=True), id=session_id)


@transaction.atomic
def count(actor, session_id, counts):
    """`counts` is {line_id: counted quantity}. Blank values are left uncounted."""
    require(actor, "stocktake.count")
    session = _locked_session(session_id)
    if session.status not in StocktakeSession.ACTIVE:
        raise Conflict("This stocktake is closed.")
    lines = {line.id: line for line in session.lines.select_related("product__unit", "batch")}
    entries = []
    for line_id, raw in counts.items():
        if raw is None or str(raw).strip() == "":
            continue
        line = lines.get(values.parse_int(line_id, "line"))
        if line is None:
            raise ServiceError("That line is not part of this stocktake.")
        if session.status == StocktakeSession.SUBMITTED and line.decision != StocktakeLine.RECOUNT:
            raise Conflict("Only lines marked for recount can change after submission.")
        entries.append((line, values.quantity_for(line.product, raw, "count", positive=False)))
    if not entries:
        raise ServiceError("Enter at least one count.")
    ledger.lock_products([line.product_id for line, _ in entries])
    batches = ledger.lock_batches([line.batch_id for line, _ in entries if line.batch_id])
    for line, quantity in entries:
        line.counted_qty = quantity
        line.expected_at_count = batches[line.batch_id].qty_remaining if line.batch_id else values.ZERO
        line.counted_by = actor
        line.counted_at = clock.now()
        line.decision = StocktakeLine.PENDING
        line.save()
    record(actor, "stocktake.counted", session,
           after={"lines": {line.id: quantity for line, quantity in entries}})
    return len(entries)


@transaction.atomic
def add_found_batch(actor, session_id, *, product_id, batch_number, qty, expiry_date=None):
    """A batch found on the shelf that the system does not know. Created on approval."""
    require(actor, "stocktake.count")
    session = _locked_session(session_id)
    if session.status != StocktakeSession.OPEN:
        raise Conflict("Found stock can be added only while counting is open.")
    product = get_or_404(
        Product.objects.select_related("unit"), id=values.parse_int(product_id, "product")
    )
    if product.id not in _scope_products(session.category):
        raise ServiceError("That product is outside this stocktake.")
    expiry = values.parse_date(expiry_date, "expiry date", required=product.tracks_expiry)
    line = StocktakeLine.objects.create(
        session=session, product=product, batch=None, found=True,
        found_batch_number=values.text(batch_number, "batch number", 60, required=True),
        found_expiry_date=expiry,
        counted_qty=values.quantity_for(product, qty, "count"),
        expected_at_count=values.ZERO, counted_by=actor, counted_at=clock.now(),
    )
    record(actor, "stocktake.counted", session, after={"found_line": line.id, "qty": line.counted_qty})
    return line


@transaction.atomic
def submit(actor, session_id):
    require(actor, "stocktake.count")
    session = _locked_session(session_id)
    if session.status != StocktakeSession.OPEN:
        raise Conflict("Only an open stocktake can be submitted.")
    if not session.lines.filter(counted_qty__isnull=False).exists():
        raise ServiceError("Nothing has been counted.")
    session.status = StocktakeSession.SUBMITTED
    session.submitted_at = clock.now()
    session.save(update_fields=["status", "submitted_at"])
    record(actor, "stocktake.submitted", session)
    return session


@transaction.atomic
def decide(actor, session_id, decisions):
    """`decisions` is {line_id: (ACCEPT, REJECT or RECOUNT, reason)}."""
    require(actor, "stocktake.manage")
    session = _locked_session(session_id)
    if session.status != StocktakeSession.SUBMITTED:
        raise Conflict("Differences are reviewed after submission.")
    lines = {line.id: line for line in session.lines.all()}
    for line_id, (decision, reason) in decisions.items():
        line = lines.get(values.parse_int(line_id, "line"))
        if line is None or line.counted_qty is None:
            raise ServiceError("Only counted lines can be reviewed.")
        values.choice(decision, "decision",
                      [StocktakeLine.ACCEPT, StocktakeLine.REJECT, StocktakeLine.RECOUNT])
        reason = values.text(reason, "reason", 300)
        if line.variance != 0 and not reason:
            raise ServiceError("Give a reason for each difference.")
        line.decision, line.reason = decision, reason
        line.save(update_fields=["decision", "reason"])
    record(actor, "stocktake.reviewed", session,
           after={"decisions": {line_id: d for line_id, (d, _) in decisions.items()}})


@transaction.atomic
def approve(actor, session_id):
    """Applies accepted differences. Returns (session, lines sent back for recount).
    If any line needs a recount, nothing is applied."""
    require(actor, "stocktake.manage")
    session = _locked_session(session_id)
    if session.status != StocktakeSession.SUBMITTED:
        raise Conflict("Only a submitted stocktake can be approved.")
    counted = list(
        session.lines.filter(counted_qty__isnull=False).select_related("product__unit")
    )
    for line in counted:
        if line.decision == StocktakeLine.RECOUNT:
            raise Conflict("Some lines are waiting for a recount.")
        if line.decision == StocktakeLine.PENDING and line.variance != 0:
            raise Conflict("Accept or reject every difference first.")
    accepted = [
        line for line in counted if line.decision == StocktakeLine.ACCEPT and line.variance != 0
    ]
    ledger.lock_products([line.product_id for line in accepted])
    batches = ledger.lock_batches([line.batch_id for line in accepted if line.batch_id])
    short = [
        line for line in accepted
        if line.batch_id and batches[line.batch_id].qty_remaining + line.variance < 0
    ]
    if short:
        for line in short:
            line.decision = StocktakeLine.RECOUNT
            line.reason = "Stock moved since the count; applying it would go below zero."
            line.save(update_fields=["decision", "reason"])
        return session, short

    session.status = StocktakeSession.APPROVED
    session.approved_by = actor
    session.approved_at = clock.now()
    session.save(update_fields=["status", "approved_by", "approved_at"])
    for line in accepted:
        if line.batch_id:
            batch = batches[line.batch_id]
        else:
            batch = ledger.new_batch(
                product=line.product, batch_number=line.found_batch_number,
                expiry_date=line.found_expiry_date, received_at=clock.now(),
                unit_cost=line.product.default_cost, qty_received=line.counted_qty,
            )
            line.batch = batch
            line.save(update_fields=["batch"])
        ledger.post_movement(batch, "ADJUSTMENT", line.variance, actor, stocktake_line=line)
    record(actor, "stocktake.approved", session, after={"adjusted_lines": len(accepted)})
    return session, []


@transaction.atomic
def cancel(actor, session_id):
    require(actor, "stocktake.manage")
    session = _locked_session(session_id)
    if session.status not in StocktakeSession.ACTIVE:
        raise Conflict("This stocktake is already closed.")
    session.status = StocktakeSession.CANCELLED
    session.save(update_fields=["status"])
    record(actor, "stocktake.cancelled", session)
    return session


def moved_batches(session):
    """Batches with stock movements since the session started: their counts need care."""
    return set(
        StockMovement.objects.filter(
            batch_id__in=session.lines.values("batch_id"), occurred_at__gte=session.started_at,
            stocktake_line__isnull=True,
        ).values_list("batch_id", flat=True)
    )

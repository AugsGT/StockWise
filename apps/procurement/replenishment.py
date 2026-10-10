"""Reorder recommendations and the draft orders made from them."""

from decimal import Decimal

from django.db import transaction
from django.db.models import F, Sum

from apps.accounts.roles import require
from apps.audit.services import record
from apps.catalog.models import Product
from apps.core import clock, config_values, idempotency, values
from apps.core.errors import Conflict, ServiceError, get_or_404
from apps.expiry import calculations as expiry_calculations
from apps.forecasting import demand
from apps.inventory import fefo, queries
from apps.procurement import calculations, services
from apps.procurement.models import POLine, PurchaseOrder, Recommendation, ReplenishmentRun
from apps.suppliers.models import SupplierProduct

ZERO = Decimal("0")


def outstanding_by_product(product_ids):
    """Ordered but not received, on approved and later orders. Drafts do not count."""
    rows = (
        POLine.objects.filter(
            product_id__in=product_ids, purchase_order__status__in=PurchaseOrder.OUTSTANDING,
            received_qty__lt=F("ordered_qty"),
        )
        .values("product_id")
        .annotate(total=Sum(F("ordered_qty") - F("received_qty")))
    )
    return {row["product_id"]: row["total"] for row in rows}


def _projected_waste(product_id, expected, lead_days, today):
    """Units expected to expire unsold within the lead time."""
    batches = list(fefo.sellable(today).filter(product_id=product_id).order_by(*fefo.ORDER))
    inputs = [(b.qty_remaining, (b.expiry_date - today).days if b.expiry_date else None) for b in batches]
    through = None if expected.source == demand.INSUFFICIENT else expected.over
    results = expiry_calculations.assess(inputs, through, Decimal("0.5"), Decimal("0.2"))
    return sum(
        (excess for (_, days), (excess, _) in zip(inputs, results)
         if excess and days is not None and days < lead_days),
        ZERO,
    )


def calculate(products=None, include_all=False):
    """One dict per product that needs attention, with every input of the formula.
    With `include_all` every product given has a row, also when nothing is needed."""
    today = clock.today()
    if products is None:
        products = Product.objects.filter(status=Product.ACTIVE)
    products = list(products.select_related("unit"))
    ids = [p.id for p in products]
    forecasts = demand.for_products(ids, today)
    available = queries.available_by_product(ids, today)
    outstanding = outstanding_by_product(ids)
    on_draft = set(
        POLine.objects.filter(product_id__in=ids, purchase_order__status=PurchaseOrder.DRAFT)
        .values_list("product_id", flat=True)
    )
    preferred = {
        link.product_id: link
        for link in SupplierProduct.objects.select_related("supplier").filter(
            product_id__in=ids, is_preferred=True, supplier__is_active=True
        )
    }
    default_lead = config_values.get("default_lead_time_days")
    review = config_values.get("review_period_days")
    subtract_waste = config_values.get("subtract_projected_waste")

    results = []
    for product in products:
        link = preferred.get(product.id)
        lead = None
        if link:
            lead = link.lead_time_days
            if lead is None:
                lead = link.supplier.default_lead_time_days
        if lead is None:
            lead = default_lead
        expected = forecasts[product.id]
        forecast = expected.over(lead + review)
        stock = available.get(product.id, ZERO)
        if subtract_waste:
            stock = max(ZERO, stock - _projected_waste(product.id, expected, lead, today))
        ordered = outstanding.get(product.id, ZERO)
        raw, quantity = calculations.replenishment(
            forecast, product.safety_stock, stock, ordered,
            link.min_order_qty if link else ZERO,
            link.order_multiple if link else Decimal(1).scaleb(-product.unit.decimal_places),
        )
        low = stock + ordered <= product.reorder_point
        if not (include_all or quantity > 0 or low):
            continue
        flags = []
        if link is None:
            flags.append("no_supplier")
        if expected.source == demand.INSUFFICIENT:
            flags.append("insufficient_history")
        if product.id in on_draft:
            flags.append("on_open_draft")
        if quantity == 0 and low:
            flags.append("review")
        results.append({
            "product": product, "supplier": link.supplier if link else None, "lead_days": lead,
            "forecast_qty": forecast, "forecast_source": expected.source,
            "safety_stock": product.safety_stock, "available": stock, "outstanding": ordered,
            "raw_qty": raw, "suggested_qty": quantity, "flags": flags,
        })
    return results


@transaction.atomic
def run(actor, idempotency_key):
    require(actor, "po.manage")
    parameters = {
        "review_period_days": config_values.get("review_period_days"),
        "default_lead_time_days": config_values.get("default_lead_time_days"),
        "subtract_projected_waste": config_values.get("subtract_projected_waste"),
        "date": str(clock.today()),
    }
    digest = idempotency.request_hash({"action": "replenishment"})
    earlier = idempotency.find_replay(
        ReplenishmentRun, "replenishment", idempotency_key, digest, actor, "run_by"
    )
    if earlier:
        return earlier
    result = ReplenishmentRun.objects.create(
        parameters=parameters, run_by=actor, created_at=clock.now(),
        idempotency_key=idempotency_key, request_hash=digest,
    )
    Recommendation.objects.bulk_create(
        [Recommendation(run=result, **fields) for fields in calculate()]
    )
    record(actor, "replenishment.run", result, after={"recommendations": result.recommendations.count()})
    return result


@transaction.atomic
def create_drafts(actor, run_id, selections):
    """`selections` is {recommendation_id: quantity}. Makes one draft order per supplier.

    Products already on an open draft are skipped, so repeating this adds nothing.
    Returns (orders created, names of skipped products).
    """
    require(actor, "po.manage")
    run_row = get_or_404(ReplenishmentRun.objects.select_for_update(no_key=True), id=run_id)
    if not selections:
        raise ServiceError("Select at least one line.")
    chosen = {}
    rows = {
        r.id: r for r in run_row.recommendations.select_related("product", "supplier")
    }
    for rec_id, quantity in selections.items():
        row = rows.get(values.parse_int(rec_id, "recommendation"))
        if row is None:
            raise ServiceError("A selected line is not part of this run.")
        if row.supplier is None:
            raise Conflict(f"{row.product.name} has no preferred supplier.")
        chosen.setdefault(row.supplier_id, []).append((row, str(quantity)))

    # One conversion at a time across all runs, so two cannot draft the same product.
    idempotency.lock("replenishment", "drafts")
    on_draft = set(
        POLine.objects.filter(purchase_order__status=PurchaseOrder.DRAFT)
        .values_list("product_id", flat=True)
    )
    orders, skipped = [], []
    for supplier_id, items in sorted(chosen.items()):
        wanted = []
        for row, quantity in items:
            if row.product_id in on_draft or row.po_line_id:
                skipped.append(row.product.name)
            else:
                wanted.append((row, quantity))
        if not wanted:
            continue
        order = services.create_order(
            actor, supplier_id=supplier_id, origin="RECOMMENDATION",
            note=f"From replenishment run {run_row.id}",
            lines=[{"product_id": row.product_id, "qty": quantity} for row, quantity in wanted],
            idempotency_key=f"run:{run_row.id}:{supplier_id}:{wanted[0][0].id}",
        )
        lines = {line.product_id: line for line in order.lines.all()}
        for row, _ in wanted:
            row.po_line = lines[row.product_id]
            row.save(update_fields=["po_line"])
        orders.append(order)
    return orders, skipped

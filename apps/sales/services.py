"""Checkout and sale cancellation."""

from django.conf import settings
from django.db import transaction

from apps.accounts.roles import require
from apps.audit.services import record
from apps.catalog.models import Product
from apps.core import clock, config_values, idempotency, numbers, values
from apps.core.errors import Conflict, NotFound, ServiceError, get_or_404
from apps.inventory import fefo, ledger
from apps.inventory.services import needs_approval
from apps.sales import pricing
from apps.sales.models import Payment, Sale, SaleAllocation, SaleLine

MAX_LINES = 200
SELLABLE_STATUSES = [Product.ACTIVE, Product.DISCONTINUED]
LINE_FIELDS = {"product_id", "qty", "discount", "expected_price"}
PAYMENT_FIELDS = {"method", "amount", "reference"}


def _items(data, name, allowed, required=True):
    if not isinstance(data, list) or (required and not data):
        raise ServiceError(f"The sale has no {name}.")
    if len(data) > MAX_LINES:
        raise ServiceError(f"Too many {name}.")
    for item in data:
        if not isinstance(item, dict) or set(item) - allowed:
            raise ServiceError(f"The {name} contain unknown fields.")
    return [{key: str(item.get(key) if item.get(key) is not None else "").strip() for key in sorted(allowed)}
            for item in data]


def _price_lines(actor, requested, products, include_tax):
    """Validates the cart against current product data and returns priced lines."""
    limit = config_values.get("cashier_discount_limit_percent")
    priced = []
    for number, item in enumerate(requested, start=1):
        product = products[int(item["product_id"])]
        if product.status not in SELLABLE_STATUSES:
            raise ServiceError(f"{product.name} is not on sale.", details={"line": number})
        quantity = values.quantity_for(product, item["qty"])
        if item["expected_price"]:
            expected = values.parse_decimal(item["expected_price"], "price", 2, minimum=0)
            if expected != product.sell_price:
                raise Conflict(
                    f"The price of {product.name} is now {product.sell_price}. Review the cart.",
                    code="PRICE_CHANGED",
                    details={"product_id": product.id, "price": str(product.sell_price)},
                )
        discount = values.parse_decimal(item["discount"] or "0", "discount", 2, minimum=0)
        gross = values.money(quantity * product.sell_price)
        if discount > gross:
            raise ServiceError(f"The discount on {product.name} exceeds its price.", details={"line": number})
        discount_by = None
        if discount > 0:
            if actor.can("sales.discount_override"):
                discount_by = actor
            elif discount * 100 > gross * limit:
                raise needs_approval(f"The discount on {product.name} is above your limit. Ask a manager.")
        amounts = pricing.line_amounts(
            quantity, product.sell_price, discount, product.tax_rate.percent, include_tax
        )
        priced.append({
            "line_no": number, "product": product, "qty": quantity, "unit_price": product.sell_price,
            "tax_percent": product.tax_rate.percent, "discount_by": discount_by, **amounts,
        })
    return priced


def _settle(requested, total):
    """Applies the payments to the total. Only cash may exceed it; the excess is change."""
    payments = []
    for item in requested:
        method = values.choice(item["method"].upper(), "payment method", Payment.METHODS)
        amount = values.parse_decimal(item["amount"], "payment amount", 2, positive=True)
        reference = values.text(item["reference"], "payment reference", 60)
        payments.append({"method": method, "tendered": amount, "reference": reference})
    paid = sum((p["tendered"] for p in payments), values.ZERO)
    if paid < total:
        raise ServiceError(f"Payments of {paid} do not cover the total of {total}.")
    non_cash = sum((p["tendered"] for p in payments if p["method"] != Payment.CASH), values.ZERO)
    if non_cash > total:
        raise ServiceError("Card and digital payments cannot exceed the total.")
    change = paid - total
    remaining_change = change
    for payment in reversed(payments):
        taken = min(remaining_change, payment["tendered"]) if payment["method"] == Payment.CASH else values.ZERO
        payment["amount"] = payment["tendered"] - taken
        remaining_change -= taken
    if any(p["amount"] <= 0 for p in payments):
        raise ServiceError("Remove the payment that is not needed.")
    return payments, change


def _totals(priced):
    names = {"subtotal": "gross", "discount_total": "discount", "tax_total": "tax_amount", "grand_total": "line_total"}
    return {
        total: values.money(sum((line[field] for line in priced), values.ZERO))
        for total, field in names.items()
    }


def quote(actor, lines):
    """Prices a cart without saving anything. Checkout calculates everything again."""
    require(actor, "sales.sell")
    requested = _items(lines, "lines", LINE_FIELDS)
    ids = [values.parse_int(item["product_id"], "product") for item in requested]
    products = Product.objects.select_related("unit", "tax_rate").in_bulk(ids)
    if len(products) != len(set(ids)):
        raise NotFound("Product not found.")
    include_tax = config_values.get("prices_include_tax")
    priced = _price_lines(actor, requested, products, include_tax)
    return {"lines": priced, "prices_include_tax": include_tax, **_totals(priced)}


def checkout(actor, *, lines, payments, idempotency_key):
    require(actor, "sales.sell")
    try:
        return _checkout(actor, lines, payments, idempotency_key)
    except Conflict as error:
        if error.code == "INSUFFICIENT_STOCK":
            # Recorded outside the rolled-back sale: a possible lost sale or stock error.
            record(actor, "sale.rejected_insufficient_stock", after=error.details)
        raise


@transaction.atomic
def _checkout(actor, lines, payments, key):
    requested = _items(lines, "lines", LINE_FIELDS)
    tendered = _items(payments, "payments", PAYMENT_FIELDS, required=False)
    digest = idempotency.request_hash({"lines": requested, "payments": tendered})
    earlier = idempotency.find_replay(Sale, "sale", key, digest, actor, "cashier")
    if earlier:
        return earlier

    product_ids = [values.parse_int(item["product_id"], "product") for item in requested]
    products = ledger.lock_products(product_ids)
    include_tax = config_values.get("prices_include_tax")
    priced = _price_lines(actor, requested, products, include_tax)
    totals = _totals(priced)
    settled, _ = _settle(tendered, totals["grand_total"])

    today = clock.today()
    stock = {pid: fefo.locked_sellable_batches(pid, today) for pid in sorted(products)}

    sale = Sale.objects.create(
        receipt_number=numbers.next_number("S"), cashier=actor, sold_at=clock.now(), business_date=today,
        prices_include_tax=include_tax, idempotency_key=key, request_hash=digest, **totals,
    )
    for fields in priced:
        product = fields["product"]
        try:
            parts = fefo.plan(stock[product.id], fields["qty"])
        except Conflict as error:
            raise Conflict(
                f"Not enough stock of {product.name}: {error.details['available']} available.",
                code="INSUFFICIENT_STOCK",
                details={"product_id": product.id, "sku": product.sku, **error.details},
            )
        line = SaleLine.objects.create(sale=sale, **fields)
        for batch, quantity in parts:
            allocation = SaleAllocation.objects.create(
                sale_line=line, batch=batch, qty=quantity, unit_cost=batch.unit_cost
            )
            ledger.post_movement(batch, "SALE", -quantity, actor, allocation=allocation)
    for payment in settled:
        Payment.objects.create(sale=sale, direction=Payment.IN, created_at=clock.now(), **payment)

    record(actor, "sale.completed", sale, after={"number": sale.receipt_number, "total": sale.grand_total})
    discounted = [line["line_no"] for line in priced if line["discount"] > 0]
    if discounted:
        record(actor, "sale.discount_authorized", sale,
               after={"lines": discounted, "total": sale.discount_total})
    return sale


def change_given(sale):
    """Cash handed back at checkout."""
    return sum(
        (p.tendered - p.amount for p in sale.payments.all() if p.direction == Payment.IN and p.tendered),
        values.money(0),
    )


@transaction.atomic
def cancel_sale(actor, sale_id, reason):
    """Reverses a whole sale on the day it was made, returning stock to the same batches."""
    require(actor, "sales.cancel")
    reason = values.text(reason, "reason", 300, required=True)
    sale = get_or_404(Sale.objects.select_for_update(no_key=True), id=sale_id)
    if sale.status != Sale.COMPLETED:
        raise Conflict(f"Sale {sale.receipt_number} is already cancelled.")
    if sale.business_date != clock.today():
        raise Conflict("Only today's sales can be cancelled. Use a return instead.")
    if sale.returns.exists():
        raise Conflict("This sale has returns and cannot be cancelled.")
    allocations = list(
        SaleAllocation.objects.filter(sale_line__sale=sale).select_related("sale_line").order_by("batch_id")
    )
    ledger.lock_products([a.sale_line.product_id for a in allocations])
    batches = ledger.lock_batches([a.batch_id for a in allocations])

    sale.status = Sale.CANCELLED
    sale.cancelled_by = actor
    sale.cancelled_at = clock.now()
    sale.cancel_reason = reason
    sale.save(update_fields=["status", "cancelled_by", "cancelled_at", "cancel_reason"])
    for allocation in allocations:
        ledger.post_movement(
            batches[allocation.batch_id], "SALE_CANCEL", allocation.qty, actor, allocation=allocation
        )
    for payment in sale.payments.filter(direction=Payment.IN):
        Payment.objects.create(
            sale=sale, direction=Payment.REFUND, method=payment.method, amount=payment.amount,
            reference=payment.reference, created_at=clock.now(),
        )
    record(actor, "sale.cancelled", sale, reason=reason, after={"refunded": sale.grand_total})
    return sale


def get_sale(actor, sale_id):
    require(actor, "sales.view")
    query = Sale.objects.select_related("cashier", "cancelled_by").prefetch_related(
        "lines__product__unit", "lines__allocations__batch", "lines__allocations__return_lines",
        "payments", "returns__lines__allocation__batch", "returns__processed_by",
    )
    return get_or_404(query, id=sale_id)


def receipt_context(sale):
    return {
        "sale": sale,
        "change": change_given(sale),
        "store_name": settings.STORE_NAME,
        "store_address": settings.STORE_ADDRESS,
        "store_tax_id": settings.STORE_TAX_ID,
        "currency": settings.CURRENCY,
    }

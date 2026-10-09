"""Read-only stock figures."""

from datetime import timedelta
from decimal import Decimal

from django.db import connection
from django.db.models import F, Min, Q, Sum

from apps.catalog.models import Product
from apps.core import clock
from apps.inventory import fefo
from apps.inventory.models import Batch, StockMovement

ZERO = Decimal("0")


def available_by_product(product_ids=None, on_date=None):
    """{product_id: sellable quantity}. Products with none are left out."""
    batches = fefo.sellable(on_date or clock.today())
    if product_ids is not None:
        batches = batches.filter(product_id__in=product_ids)
    rows = batches.values("product_id").annotate(total=Sum("qty_remaining"))
    return {row["product_id"]: row["total"] for row in rows}


def stock_status(product_ids=None, on_date=None):
    """{product_id: available, expired, quarantined} quantities."""
    today = on_date or clock.today()
    batches = Batch.objects.filter(qty_remaining__gt=0)
    if product_ids is not None:
        batches = batches.filter(product_id__in=product_ids)
    expired = Q(expiry_date__lt=today)
    held = Q(hold_status=Batch.QUARANTINED)
    rows = batches.values("product_id").annotate(
        available=Sum("qty_remaining", filter=~held & ~Q(expiry_date__lt=today, expiry_date__isnull=False)),
        expired=Sum("qty_remaining", filter=expired),
        quarantined=Sum("qty_remaining", filter=held & ~Q(expiry_date__lt=today, expiry_date__isnull=False)),
    )
    return {
        row["product_id"]: {name: row[name] or ZERO for name in ("available", "expired", "quarantined")}
        for row in rows
    }


def stock_rows(products, on_date=None):
    """One row per product with its stock figures and a low-stock flag."""
    products = list(products)
    figures = stock_status([product.id for product in products], on_date)
    empty = {"available": ZERO, "expired": ZERO, "quarantined": ZERO}
    rows = []
    for product in products:
        row = {"product": product, **figures.get(product.id, empty)}
        row["out_of_stock"] = row["available"] == 0
        row["low"] = product.status == Product.ACTIVE and row["available"] <= product.reorder_point
        rows.append(row)
    return rows


def batches(product_id=None, with_stock=True):
    result = Batch.objects.select_related("product__unit", "supplier").order_by("product__name", *fefo.ORDER)
    if product_id:
        result = result.filter(product_id=product_id)
    if with_stock:
        result = result.filter(qty_remaining__gt=0)
    return result


def expiring_batches(days, on_date=None):
    """Batches with stock that expire within `days`, including already expired ones."""
    today = on_date or clock.today()
    return (
        Batch.objects.select_related("product__unit", "supplier")
        .filter(qty_remaining__gt=0, expiry_date__isnull=False)
        .filter(expiry_date__lte=today + timedelta(days=days))
        .annotate(value=F("qty_remaining") * F("unit_cost"))
        .order_by("expiry_date", "id")
    )


def reconcile():
    """Batches whose stored balance differs from their ledger. Normally empty."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT b.id, b.batch_number, b.qty_remaining, coalesce(sum(m.quantity), 0)
              FROM inventory_batch b LEFT JOIN stock_movement m ON m.batch_id = b.id
             GROUP BY b.id
            HAVING b.qty_remaining <> coalesce(sum(m.quantity), 0)
             ORDER BY b.id
            """
        )
        return [
            {"batch_id": row[0], "batch_number": row[1], "balance": row[2], "ledger": row[3]}
            for row in cursor.fetchall()
        ]


def next_expiry(product_ids, on_date=None):
    """{product_id: earliest expiry date among its sellable batches}."""
    batches = fefo.sellable(on_date or clock.today()).filter(
        product_id__in=product_ids, expiry_date__isnull=False
    )
    rows = batches.values("product_id").annotate(first=Min("expiry_date")).order_by()
    return {row["product_id"]: row["first"] for row in rows}


def sale_history(batch_ids, start, end):
    """Stock movements caused by sales, cancellations and returns, newest first."""
    return (
        StockMovement.objects.filter(batch_id__in=batch_ids, business_date__range=(start, end))
        .filter(Q(allocation__isnull=False) | Q(return_line__isnull=False))
        .select_related("allocation__sale_line__sale", "return_line__sale_return__sale")
        .order_by("-occurred_at", "-id")
    )

"""Catalogue, suppliers, inventory and receiving."""

from typing import Optional

from django.core.paginator import Paginator
from ninja import Router, Status

from apps.accounts.roles import require
from apps.api import serializers as show
from apps.api.base import Input, idempotency_key
from apps.catalog import queries as catalog_queries
from apps.catalog import services as catalog
from apps.core import values
from apps.core.errors import NotFound, get_or_404
from apps.inventory import queries as stock
from apps.inventory import services as inventory
from apps.inventory.models import Batch, GoodsReceipt, WastageRecord
from apps.procurement import receiving
from apps.suppliers import services as suppliers
from apps.suppliers.models import Supplier, SupplierProduct

router = Router()
PAGE_SIZE = 50


def page_of(queryset, page, convert):
    current = Paginator(queryset, PAGE_SIZE).get_page(page)
    return {
        "total_count": current.paginator.count, "page": current.number,
        "pages": current.paginator.num_pages, "items": [convert(item) for item in current],
    }


def _products_page(user, queryset, page):
    current = Paginator(queryset.prefetch_related("barcodes"), PAGE_SIZE).get_page(page)
    available = stock.available_by_product([p.id for p in current])
    return {
        "total_count": current.paginator.count, "page": current.number, "pages": current.paginator.num_pages,
        "items": [show.product(p, user, available.get(p.id, 0)) for p in current],
    }


def _one_product(user, product_id):
    product = get_or_404(catalog_queries.products().prefetch_related("barcodes"), id=product_id)
    available = stock.available_by_product([product.id]).get(product.id, 0)
    return show.product(product, user, available)


# ---------------------------------------------------------------- products
@router.get("/products", tags=["catalogue"])
def list_products(request, q: str = "", status: str = "", page: int = 1):
    require(request.user, "catalog.view")
    return _products_page(request.user, catalog_queries.search(q, status or None), page)


@router.get("/products/lookup", tags=["catalogue"])
def lookup_product(request, code: str):
    """Exact barcode or SKU, as sent by a scanner."""
    require(request.user, "catalog.view")
    product = catalog_queries.find_by_code(code)
    if product is None:
        raise NotFound("No product has that barcode or SKU.")
    return _one_product(request.user, product.id)


@router.get("/products/{product_id}", tags=["catalogue"])
def get_product(request, product_id: int):
    require(request.user, "catalog.view")
    return _one_product(request.user, product_id)


class ProductIn(Input):
    sku: Optional[str] = None
    name: Optional[str] = None
    category_id: Optional[int] = None
    brand_id: Optional[int] = None
    unit_id: Optional[int] = None
    tax_rate_id: Optional[int] = None
    sell_price: Optional[str] = None
    default_cost: Optional[str] = None
    safety_stock: Optional[str] = None
    reorder_point: Optional[str] = None
    tracks_expiry: Optional[bool] = None
    min_shelf_life_days: Optional[int] = None
    restock_returns: Optional[bool] = None


class NewProductIn(ProductIn):
    barcodes: list[str] = []


@router.post("/products", tags=["catalogue"], response={201: dict})
def create_product(request, body: NewProductIn):
    data = body.dict(exclude_unset=True)
    barcodes = data.pop("barcodes", [])
    product = catalog.create_product(request.user, data, barcodes)
    return Status(201, _one_product(request.user, product.id))


@router.patch("/products/{product_id}", tags=["catalogue"])
def update_product(request, product_id: int, body: ProductIn):
    catalog.update_product(request.user, product_id, body.dict(exclude_unset=True))
    return _one_product(request.user, product_id)


class StatusIn(Input):
    status: str


@router.post("/products/{product_id}/status", tags=["catalogue"])
def set_product_status(request, product_id: int, body: StatusIn):
    catalog.set_status(request.user, product_id, body.status)
    return _one_product(request.user, product_id)


class BarcodeIn(Input):
    barcode: str


@router.post("/products/{product_id}/barcodes", tags=["catalogue"], response={201: dict})
def add_barcode(request, product_id: int, body: BarcodeIn):
    catalog.add_barcode(request.user, product_id, body.barcode)
    return Status(201, _one_product(request.user, product_id))


# ---------------------------------------------------------------- suppliers
@router.get("/suppliers", tags=["suppliers"])
def list_suppliers(request, q: str = "", page: int = 1):
    require(request.user, "suppliers.view")
    queryset = Supplier.objects.filter(name__icontains=q.replace("\x00", ""))
    return page_of(queryset, page, show.supplier)


@router.get("/suppliers/{supplier_id}", tags=["suppliers"])
def get_supplier(request, supplier_id: int):
    require(request.user, "suppliers.view")
    supplier = get_or_404(Supplier.objects, id=supplier_id)
    links = SupplierProduct.objects.filter(supplier=supplier).select_related("supplier", "product")
    return {**show.supplier(supplier), "products": [show.supplier_product(link) for link in links]}


class SupplierIn(Input):
    name: Optional[str] = None
    contact: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    tax_id: Optional[str] = None
    default_lead_time_days: Optional[int] = None
    is_active: Optional[bool] = None


@router.post("/suppliers", tags=["suppliers"], response={201: dict})
def create_supplier(request, body: SupplierIn):
    return Status(201, show.supplier(suppliers.save_supplier(request.user, body.dict(exclude_unset=True))))


@router.patch("/suppliers/{supplier_id}", tags=["suppliers"])
def update_supplier(request, supplier_id: int, body: SupplierIn):
    return show.supplier(suppliers.save_supplier(request.user, body.dict(exclude_unset=True), supplier_id))


class SupplierProductIn(Input):
    unit_cost: str
    supplier_sku: str = ""
    lead_time_days: Optional[int] = None
    min_order_qty: str = "0"
    order_multiple: str = "1"
    is_preferred: bool = False


@router.put("/suppliers/{supplier_id}/products/{product_id}", tags=["suppliers"])
def link_supplier_product(request, supplier_id: int, product_id: int, body: SupplierProductIn):
    link = suppliers.link_product(request.user, supplier_id, product_id, **body.dict())
    return show.supplier_product(link)


# ---------------------------------------------------------------- stock
@router.get("/stock", tags=["inventory"])
def list_stock(request, q: str = "", page: int = 1):
    require(request.user, "stock.view")
    current = Paginator(catalog_queries.search(q), PAGE_SIZE).get_page(page)
    return {
        "total_count": current.paginator.count, "page": current.number, "pages": current.paginator.num_pages,
        "items": [
            {"product_id": r["product"].id, "product": r["product"].name, "available": r["available"],
             "expired": r["expired"], "quarantined": r["quarantined"], "low": r["low"]}
            for r in stock.stock_rows(current)
        ],
    }


@router.get("/batches", tags=["inventory"])
def list_batches(request, product_id: Optional[int] = None, include_empty: bool = False, page: int = 1):
    require(request.user, "stock.view")
    return page_of(stock.batches(product_id, with_stock=not include_empty), page, show.batch)


@router.get("/batches/{batch_id}", tags=["inventory"])
def get_batch(request, batch_id: int):
    require(request.user, "stock.view")
    batch = get_or_404(Batch.objects.select_related("product"), id=batch_id)
    movements = batch.movements.select_related("actor")
    return {**show.batch(batch), "movements": [show.movement(m) for m in movements]}


@router.get("/expiring", tags=["inventory"])
def expiring(request, days: int = 30, page: int = 1):
    require(request.user, "stock.view")
    days = values.parse_int(days, "days", minimum=0, maximum=3650)
    return page_of(stock.expiring_batches(days), page, show.batch)


class QuantityIn(Input):
    batch_id: int
    qty: str


class WastageIn(QuantityIn):
    reason_code: str
    notes: str = ""


def _wastage(row):
    return {"id": row.id, "batch_id": row.batch_id, "qty": row.qty, "reason_code": row.reason_code,
            "value": row.value, "business_date": row.business_date}


@router.get("/wastage", tags=["inventory"])
def list_wastage(request, page: int = 1):
    require(request.user, "stock.view")
    return page_of(WastageRecord.objects.all(), page, _wastage)


@router.post("/wastage", tags=["inventory"], response={201: dict})
def record_wastage(request, body: WastageIn):
    row = inventory.record_wastage(request.user, idempotency_key=idempotency_key(request), **body.dict())
    return Status(201, {"id": row.id, "batch_id": row.batch_id, "qty": row.qty, "kind": row.kind, "value": row.value})


class AdjustmentIn(QuantityIn):
    reason: str


@router.post("/adjustments", tags=["inventory"], response={201: dict})
def adjust(request, body: AdjustmentIn):
    row = inventory.adjust_stock(request.user, idempotency_key=idempotency_key(request), **body.dict())
    return Status(201, {"id": row.id, "batch_id": row.batch_id, "qty": row.qty})


class HoldIn(Input):
    status: str
    reason: str


@router.post("/batches/{batch_id}/hold", tags=["inventory"])
def hold(request, batch_id: int, body: HoldIn):
    batch = inventory.set_hold_status(request.user, batch_id, body.status, body.reason)
    return show.batch(batch)


# ---------------------------------------------------------------- receiving
class ReceiptLineIn(Input):
    product_id: Optional[int] = None
    po_line_id: Optional[int] = None
    qty: str
    unit_cost: str
    batch_number: str
    expiry_date: str = ""
    mfg_date: str = ""


class ReceiptIn(Input):
    kind: str
    supplier_id: Optional[int] = None
    purchase_order_id: Optional[int] = None
    supplier_ref: str = ""
    note: str = ""
    lines: list[ReceiptLineIn]


@router.post("/receipts", tags=["receiving"], response={201: dict})
def post_receipt(request, body: ReceiptIn):
    receipt = receiving.post_receipt(request.user, body.dict(), idempotency_key(request))
    return Status(201, show.receipt(receipt))


@router.get("/receipts", tags=["receiving"])
def list_receipts(request, page: int = 1):
    require(request.user, "stock.view")
    return page_of(GoodsReceipt.objects.prefetch_related("lines"), page, show.receipt)


@router.get("/receipts/{receipt_id}", tags=["receiving"])
def get_receipt(request, receipt_id: int):
    require(request.user, "stock.view")
    return show.receipt(get_or_404(GoodsReceipt.objects, id=receipt_id))


class ReasonIn(Input):
    reason: str


@router.post("/receipts/{receipt_id}/reverse", tags=["receiving"])
def reverse_receipt(request, receipt_id: int, body: ReasonIn):
    return show.receipt(receiving.reverse_receipt(request.user, receipt_id, body.reason))

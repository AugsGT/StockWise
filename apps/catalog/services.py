from django.db import IntegrityError, transaction

from apps.accounts.roles import require
from apps.audit.services import record
from apps.catalog.models import Brand, Category, Product, ProductBarcode, TaxRate, Unit
from apps.core import values
from apps.core.errors import Conflict, ServiceError, get_or_404

PRODUCT_FIELDS = [
    "sku", "name", "category_id", "brand_id", "unit_id", "tax_rate_id", "sell_price", "default_cost",
    "safety_stock", "reorder_point", "tracks_expiry", "min_shelf_life_days", "restock_returns",
]
REQUIRED_FIELDS = ["sku", "name", "category_id", "unit_id", "tax_rate_id", "sell_price"]


def _save(instance, duplicate_message):
    try:
        with transaction.atomic():
            instance.save()
    except IntegrityError:
        raise Conflict(duplicate_message, code="DUPLICATE")
    return instance


@transaction.atomic
def create_reference(actor, kind, data):
    """Creates a category, brand, unit or tax rate."""
    require(actor, "catalog.manage")
    name = values.text(data.get("name"), "name", 80, required=True)
    if kind == "category":
        parent = values.parse_int(data.get("parent_id"), "parent", required=False)
        item = Category(name=name, parent=get_or_404(Category.objects, id=parent) if parent else None)
    elif kind == "brand":
        item = Brand(name=name)
    elif kind == "unit":
        places = values.parse_int(data.get("decimal_places") or 0, "decimal places", minimum=0, maximum=3)
        item = Unit(name=values.text(name, "name", 30), decimal_places=places)
    elif kind == "tax_rate":
        percent = values.parse_decimal(data.get("percent"), "percent", 2, minimum=0)
        if percent > 100:
            raise ServiceError("Tax percent cannot exceed 100.")
        item = TaxRate(name=values.text(name, "name", 40), percent=percent)
    else:
        raise ServiceError("Unknown reference type.")
    _save(item, f"A {kind.replace('_', ' ')} with that name already exists.")
    record(actor, f"{kind}.created", item, after={"name": item.name})
    return item


def _clean(data, product):
    """Validates the given fields and applies them to the product."""
    unknown = set(data) - set(PRODUCT_FIELDS)
    if unknown:
        raise ServiceError(f"Unknown fields: {', '.join(sorted(unknown))}.")
    if "sku" in data:
        product.sku = values.text(data["sku"], "SKU", 40, required=True)
    if "name" in data:
        product.name = values.text(data["name"], "name", 150, required=True)
    for name, model in [("category", Category), ("unit", Unit), ("tax_rate", TaxRate)]:
        if f"{name}_id" in data:
            related_id = values.parse_int(data[f"{name}_id"], name.replace("_", " "))
            setattr(product, name, get_or_404(model.objects, id=related_id))
    if "brand_id" in data:
        brand_id = values.parse_int(data["brand_id"], "brand", required=False)
        product.brand = get_or_404(Brand.objects, id=brand_id) if brand_id else None
    for field, places in [("sell_price", 2), ("default_cost", 4), ("safety_stock", 3), ("reorder_point", 3)]:
        if field in data:
            raw = "0" if data[field] is None or str(data[field]).strip() == "" else data[field]
            setattr(product, field, values.parse_decimal(raw, field.replace("_", " "), places, minimum=0))
    for field in ("tracks_expiry", "restock_returns"):
        if field in data:
            setattr(product, field, bool(data[field]))
    if "min_shelf_life_days" in data:
        product.min_shelf_life_days = values.parse_int(
            data["min_shelf_life_days"] or 0, "minimum shelf life", minimum=0, maximum=3650
        )


def _snapshot(product):
    return {field: getattr(product, field) for field in PRODUCT_FIELDS + ["status"]}


@transaction.atomic
def create_product(actor, data, barcodes=()):
    require(actor, "catalog.manage")
    missing = [field for field in REQUIRED_FIELDS if data.get(field) in (None, "")]
    if missing:
        raise ServiceError(f"Required: {', '.join(field.removesuffix('_id') for field in missing)}.")
    product = Product(status=Product.INACTIVE)
    _clean(data, product)
    _save(product, "A product with that SKU already exists.")
    record(actor, "product.created", product, after=_snapshot(product))
    for barcode in barcodes:
        add_barcode(actor, product.id, barcode)
    return product


@transaction.atomic
def update_product(actor, product_id, data):
    require(actor, "catalog.manage")
    locked = Product.objects.select_for_update(no_key=True, of=("self",)).select_related("unit")
    product = get_or_404(locked, id=product_id)
    before = _snapshot(product)
    _clean(data, product)
    after = _snapshot(product)
    changed = {field for field in before if before[field] != after[field]}
    if not changed:
        return product
    if changed & {"tracks_expiry", "unit_id"} and product.batches.exists():
        raise Conflict("Unit and expiry tracking cannot change once the product has stock history.")
    if product.status == Product.ACTIVE and product.sell_price <= 0:
        raise ServiceError("An active product needs a selling price above zero.")
    _save(product, "A product with that SKU already exists.")
    record(
        actor, "product.updated", product,
        before={field: before[field] for field in changed}, after={field: after[field] for field in changed},
    )
    if "sell_price" in changed:
        record(
            actor, "product.price_changed", product,
            before={"sell_price": before["sell_price"]}, after={"sell_price": after["sell_price"]},
        )
    return product


@transaction.atomic
def set_status(actor, product_id, status):
    require(actor, "catalog.manage")
    values.choice(status, "status", Product.STATUSES)
    product = get_or_404(Product.objects.select_for_update(no_key=True), id=product_id)
    if product.status == status:
        return product
    if status == Product.ACTIVE and product.sell_price <= 0:
        raise ServiceError("Set a selling price above zero before activating.")
    before = product.status
    product.status = status
    product.save(update_fields=["status"])
    record(actor, "product.status_changed", product, before={"status": before}, after={"status": status})
    return product


@transaction.atomic
def add_barcode(actor, product_id, barcode):
    require(actor, "catalog.manage")
    product = get_or_404(Product.objects, id=product_id)
    row = ProductBarcode(product=product, barcode=values.text(barcode, "barcode", 64, required=True))
    _save(row, "That barcode already belongs to a product.")
    record(actor, "product.barcode_added", product, after={"barcode": row.barcode})
    return row


@transaction.atomic
def remove_barcode(actor, product_id, barcode_id):
    require(actor, "catalog.manage")
    row = get_or_404(ProductBarcode.objects.select_related("product"), id=barcode_id, product_id=product_id)
    record(actor, "product.barcode_removed", row.product, before={"barcode": row.barcode})
    row.delete()

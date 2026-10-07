from django.db import IntegrityError, transaction

from apps.accounts.roles import require
from apps.audit.services import record
from apps.catalog.models import Product
from apps.core import values
from apps.core.errors import Conflict, ServiceError, get_or_404
from apps.suppliers.models import Supplier, SupplierProduct

TEXT_FIELDS = {"name": 120, "contact": 120, "phone": 40, "email": 120, "address": 300, "tax_id": 60}


@transaction.atomic
def save_supplier(actor, data, supplier_id=None):
    require(actor, "suppliers.manage")
    unknown = set(data) - set(TEXT_FIELDS) - {"default_lead_time_days", "is_active"}
    if unknown:
        raise ServiceError(f"Unknown fields: {', '.join(sorted(unknown))}.")
    supplier = get_or_404(Supplier.objects.select_for_update(), id=supplier_id) if supplier_id else Supplier()
    for field, length in TEXT_FIELDS.items():
        if field in data:
            label = field.replace("_", " ")
            setattr(supplier, field, values.text(data[field], label, length, required=field == "name"))
    if not supplier.name:
        raise ServiceError("name is required.")
    if "default_lead_time_days" in data:
        supplier.default_lead_time_days = values.parse_int(
            data["default_lead_time_days"], "lead time", minimum=0, maximum=365, required=False
        )
    if "is_active" in data:
        supplier.is_active = bool(data["is_active"])
    try:
        with transaction.atomic():
            supplier.save()
    except IntegrityError:
        raise Conflict("A supplier with that name already exists.", code="DUPLICATE")
    action = "supplier.updated" if supplier_id else "supplier.created"
    record(actor, action, supplier, after={"name": supplier.name, "is_active": supplier.is_active})
    return supplier


@transaction.atomic
def link_product(actor, supplier_id, product_id, *, unit_cost, supplier_sku="", lead_time_days=None,
                 min_order_qty="0", order_multiple="1", is_preferred=False):
    """Adds or updates one product offered by a supplier."""
    require(actor, "suppliers.manage")
    supplier = get_or_404(Supplier.objects, id=supplier_id)
    # Locking the product serialises changes of its preferred supplier.
    product = get_or_404(Product.objects.select_for_update(no_key=True), id=product_id)
    link = SupplierProduct.objects.filter(supplier=supplier, product=product).first()
    before = {"unit_cost": link.unit_cost} if link else None
    link = link or SupplierProduct(supplier=supplier, product=product)
    link.unit_cost = values.parse_decimal(unit_cost, "unit cost", 4, minimum=0)
    link.supplier_sku = values.text(supplier_sku, "supplier SKU", 60)
    link.lead_time_days = values.parse_int(lead_time_days, "lead time", minimum=0, maximum=365, required=False)
    link.min_order_qty = values.parse_decimal(min_order_qty or "0", "minimum order", 3, minimum=0)
    link.order_multiple = values.parse_decimal(order_multiple or "1", "order multiple", 3, positive=True)
    link.is_preferred = bool(is_preferred)
    if link.is_preferred:
        others = SupplierProduct.objects.filter(product=product, is_preferred=True).exclude(pk=link.pk)
        others.update(is_preferred=False)
    link.save()
    after = {"supplier": supplier.id, "product": product.id, "unit_cost": link.unit_cost, "preferred": link.is_preferred}
    record(actor, "supplier_product.changed", link, before=before, after=after)
    return link


@transaction.atomic
def unlink_product(actor, link_id):
    require(actor, "suppliers.manage")
    link = get_or_404(SupplierProduct.objects, id=link_id)
    record(actor, "supplier_product.removed", link, before={"supplier": link.supplier_id, "product": link.product_id})
    link.delete()

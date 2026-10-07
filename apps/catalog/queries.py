from django.db.models import Q

from apps.catalog.models import Product


def products():
    return Product.objects.select_related("category", "unit", "tax_rate", "brand")


def search(query="", status=None):
    result = products()
    if status:
        result = result.filter(status=status)
    query = (query or "").strip().replace("\x00", "")
    if query:
        result = result.filter(
            Q(name__icontains=query) | Q(sku__iexact=query) | Q(barcodes__barcode=query)
        ).distinct()
    return result.order_by("name", "id")


def find_by_code(code):
    """Exact barcode first, then exact SKU. Used by the scanner."""
    code = (code or "").strip().replace("\x00", "")
    if not code:
        return None
    return products().filter(barcodes__barcode=code).first() or products().filter(sku__iexact=code).first()

from django.db import models
from django.db.models import Q


class Supplier(models.Model):
    name = models.CharField(max_length=120, unique=True)
    contact = models.CharField(max_length=120, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    email = models.CharField(max_length=120, blank=True)
    address = models.CharField(max_length=300, blank=True)
    tax_id = models.CharField(max_length=60, blank=True)
    default_lead_time_days = models.PositiveIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "supplier"
        ordering = ["name"]

    def __str__(self):
        return self.name


class SupplierProduct(models.Model):
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="supplied")
    product = models.ForeignKey("catalog.Product", on_delete=models.PROTECT, related_name="supplier_links")
    supplier_sku = models.CharField(max_length=60, blank=True)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4)
    lead_time_days = models.PositiveIntegerField(null=True, blank=True)
    min_order_qty = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    order_multiple = models.DecimalField(max_digits=12, decimal_places=3, default=1)
    is_preferred = models.BooleanField(default=False)

    class Meta:
        db_table = "supplier_product"
        ordering = ["supplier__name", "product__name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["supplier", "product"], name="supplier_product_uniq"),
            models.UniqueConstraint(fields=["product"], condition=Q(is_preferred=True), name="one_preferred_supplier"),
            models.CheckConstraint(
                condition=Q(unit_cost__gte=0, min_order_qty__gte=0, order_multiple__gt=0),
                name="supplier_product_values",
            ),
        ]

from django.db import models
from django.db.models import Q


class Category(models.Model):
    name = models.CharField(max_length=80)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children")

    class Meta:
        db_table = "category"
        ordering = ["name"]
        verbose_name_plural = "categories"
        constraints = [
            models.UniqueConstraint(fields=["parent", "name"], name="category_name_uniq", nulls_distinct=False)
        ]

    def __str__(self):
        return self.name


class Brand(models.Model):
    name = models.CharField(max_length=80, unique=True)

    class Meta:
        db_table = "brand"
        ordering = ["name"]

    def __str__(self):
        return self.name


class Unit(models.Model):
    name = models.CharField(max_length=30, unique=True)
    decimal_places = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "unit"
        ordering = ["name"]
        constraints = [models.CheckConstraint(condition=Q(decimal_places__lte=3), name="unit_places")]

    def __str__(self):
        return self.name


class TaxRate(models.Model):
    name = models.CharField(max_length=40, unique=True)
    percent = models.DecimalField(max_digits=5, decimal_places=2)

    class Meta:
        db_table = "tax_rate"
        ordering = ["name"]
        constraints = [models.CheckConstraint(condition=Q(percent__gte=0, percent__lte=100), name="tax_percent")]

    def __str__(self):
        return f"{self.name} ({self.percent}%)"


class Product(models.Model):
    ACTIVE, INACTIVE, DISCONTINUED = "ACTIVE", "INACTIVE", "DISCONTINUED"
    STATUSES = [ACTIVE, INACTIVE, DISCONTINUED]

    sku = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=150)
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    brand = models.ForeignKey(Brand, null=True, blank=True, on_delete=models.PROTECT)
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT)
    tax_rate = models.ForeignKey(TaxRate, on_delete=models.PROTECT)
    sell_price = models.DecimalField(max_digits=12, decimal_places=2)
    default_cost = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    safety_stock = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    reorder_point = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    tracks_expiry = models.BooleanField(default=True)
    min_shelf_life_days = models.PositiveIntegerField(default=0)
    restock_returns = models.BooleanField(default=False)
    status = models.CharField(max_length=12, default=INACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "product"
        ordering = ["name", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(sell_price__gte=0, default_cost__gte=0, safety_stock__gte=0, reorder_point__gte=0),
                name="product_non_negative",
            ),
            models.CheckConstraint(
                condition=Q(status__in=["ACTIVE", "INACTIVE", "DISCONTINUED"]), name="product_status"
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.sku})"


class ProductBarcode(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="barcodes")
    barcode = models.CharField(max_length=64, unique=True)

    class Meta:
        db_table = "product_barcode"
        ordering = ["id"]

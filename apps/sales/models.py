from django.db import models
from django.db.models import F, Q

from apps.inventory.models import optional, required


class Sale(models.Model):
    COMPLETED, CANCELLED = "COMPLETED", "CANCELLED"

    receipt_number = models.CharField(max_length=20, unique=True)
    status = models.CharField(max_length=10, default=COMPLETED)
    cashier = required("accounts.User", related_name="+")
    sold_at = models.DateTimeField()
    business_date = models.DateField()
    prices_include_tax = models.BooleanField()
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)
    discount_total = models.DecimalField(max_digits=12, decimal_places=2)
    tax_total = models.DecimalField(max_digits=12, decimal_places=2)
    grand_total = models.DecimalField(max_digits=12, decimal_places=2)
    idempotency_key = models.CharField(max_length=100, unique=True)
    request_hash = models.CharField(max_length=64)
    cancelled_by = optional("accounts.User", related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        db_table = "sale"
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(condition=Q(status__in=["COMPLETED", "CANCELLED"]), name="sale_status"),
            models.CheckConstraint(
                condition=Q(subtotal__gte=0, discount_total__gte=0, tax_total__gte=0, grand_total__gte=0),
                name="sale_totals_non_negative",
            ),
        ]
        indexes = [models.Index(fields=["business_date"])]


class SaleLine(models.Model):
    sale = required(Sale, related_name="lines")
    line_no = models.PositiveIntegerField()
    product = required("catalog.Product", related_name="+")
    qty = models.DecimalField(max_digits=12, decimal_places=3)
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    gross = models.DecimalField(max_digits=12, decimal_places=2)
    discount = models.DecimalField(max_digits=12, decimal_places=2)
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2)
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2)
    line_total = models.DecimalField(max_digits=12, decimal_places=2)
    discount_by = optional("accounts.User", related_name="+")

    class Meta:
        db_table = "sale_line"
        ordering = ["line_no"]
        constraints = [
            models.UniqueConstraint(fields=["sale", "line_no"], name="sale_line_no_uniq"),
            models.CheckConstraint(condition=Q(qty__gt=0), name="sale_line_qty"),
            models.CheckConstraint(
                condition=Q(discount__gte=0, discount__lte=F("gross"), unit_price__gte=0,
                            line_total__gte=0, tax_amount__gte=0),
                name="sale_line_amounts",
            ),
        ]
        indexes = [models.Index(fields=["product", "sale"])]


class SaleAllocation(models.Model):
    """The batch (or batches) each sale line was taken from."""

    sale_line = required(SaleLine, related_name="allocations")
    batch = required("inventory.Batch", related_name="allocations")
    qty = models.DecimalField(max_digits=12, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4)

    class Meta:
        db_table = "sale_allocation"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["sale_line", "batch"], name="allocation_uniq"),
            models.CheckConstraint(condition=Q(qty__gt=0), name="allocation_qty"),
        ]


class SaleReturn(models.Model):
    number = models.CharField(max_length=20, unique=True)
    sale = required(Sale, related_name="returns")
    processed_by = required("accounts.User", related_name="+")
    approved_by = optional("accounts.User", related_name="+")
    reason = models.CharField(max_length=300)
    returned_at = models.DateTimeField()
    business_date = models.DateField()
    refund_total = models.DecimalField(max_digits=12, decimal_places=2)
    idempotency_key = models.CharField(max_length=100, unique=True)
    request_hash = models.CharField(max_length=64)

    class Meta:
        db_table = "sale_return"
        ordering = ["-id"]
        indexes = [models.Index(fields=["business_date"])]


class SaleReturnLine(models.Model):
    RESTOCK, QUARANTINE, DISPOSE = "RESTOCK", "QUARANTINE", "DISPOSE"
    DISPOSITIONS = [RESTOCK, QUARANTINE, DISPOSE]

    sale_return = required(SaleReturn, related_name="lines")
    allocation = required(SaleAllocation, related_name="return_lines")
    target_batch = required("inventory.Batch", related_name="return_lines")
    qty = models.DecimalField(max_digits=12, decimal_places=3)
    disposition = models.CharField(max_length=10)
    refund_amount = models.DecimalField(max_digits=12, decimal_places=2)
    condition_note = models.CharField(max_length=300, blank=True)

    class Meta:
        db_table = "sale_return_line"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["target_batch"], condition=Q(disposition="QUARANTINE"), name="one_quarantine_batch_per_line"
            ),
            models.CheckConstraint(condition=Q(qty__gt=0, refund_amount__gte=0), name="return_line_values"),
            models.CheckConstraint(
                condition=Q(disposition__in=["RESTOCK", "QUARANTINE", "DISPOSE"]), name="return_disposition"
            ),
        ]


class Payment(models.Model):
    """A recorded payment. No payment gateway is connected."""

    IN, REFUND = "IN", "REFUND"
    CASH, CARD, DIGITAL = "CASH", "CARD", "DIGITAL"
    METHODS = [CASH, CARD, DIGITAL]

    sale = required(Sale, related_name="payments")
    sale_return = optional(SaleReturn, related_name="payments")
    direction = models.CharField(max_length=6)
    method = models.CharField(max_length=10)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    tendered = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    reference = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField()

    class Meta:
        db_table = "payment"
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_amount"),
            models.CheckConstraint(condition=Q(direction__in=["IN", "REFUND"]), name="payment_direction"),
            models.CheckConstraint(condition=Q(method__in=["CASH", "CARD", "DIGITAL"]), name="payment_method"),
        ]

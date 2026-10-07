from django.db import models
from django.db.models import Q

from apps.inventory.models import optional, required


class PurchaseOrder(models.Model):
    DRAFT, APPROVED, SUBMITTED, CONFIRMED = "DRAFT", "APPROVED", "SUBMITTED", "CONFIRMED"
    PARTIALLY_RECEIVED, RECEIVED, CLOSED, CANCELLED = "PARTIALLY_RECEIVED", "RECEIVED", "CLOSED", "CANCELLED"
    STATUSES = [DRAFT, APPROVED, SUBMITTED, CONFIRMED, PARTIALLY_RECEIVED, RECEIVED, CLOSED, CANCELLED]
    # Ordered but not yet delivered stock counts for these.
    OUTSTANDING = [APPROVED, SUBMITTED, CONFIRMED, PARTIALLY_RECEIVED]
    ORIGINS = ["MANUAL", "RECOMMENDATION", "ASSISTANT"]

    number = models.CharField(max_length=20, unique=True)
    supplier = required("suppliers.Supplier", related_name="purchase_orders")
    status = models.CharField(max_length=20, default=DRAFT)
    origin = models.CharField(max_length=15, default="MANUAL")
    version = models.PositiveIntegerField(default=1)
    note = models.CharField(max_length=500, blank=True)
    expected_date = models.DateField(null=True, blank=True)
    created_by = required("accounts.User", related_name="+")
    created_at = models.DateTimeField()
    approved_by = optional("accounts.User", related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    close_reason = models.CharField(max_length=300, blank=True)
    idempotency_key = models.CharField(max_length=100, unique=True)
    request_hash = models.CharField(max_length=64)

    class Meta:
        db_table = "purchase_order"
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=[
                    "DRAFT", "APPROVED", "SUBMITTED", "CONFIRMED",
                    "PARTIALLY_RECEIVED", "RECEIVED", "CLOSED", "CANCELLED",
                ]),
                name="po_status",
            ),
            models.CheckConstraint(
                condition=Q(status__in=["DRAFT", "CANCELLED"])
                | Q(approved_by__isnull=False, approved_at__isnull=False),
                name="po_approval_recorded",
            ),
            models.CheckConstraint(
                condition=Q(origin__in=["MANUAL", "RECOMMENDATION", "ASSISTANT"]), name="po_origin"
            ),
        ]
        indexes = [models.Index(fields=["supplier", "status"])]


class POLine(models.Model):
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="lines")
    product = required("catalog.Product", related_name="+")
    ordered_qty = models.DecimalField(max_digits=12, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4)
    received_qty = models.DecimalField(max_digits=12, decimal_places=3, default=0)

    class Meta:
        db_table = "po_line"
        ordering = ["id"]
        verbose_name = "order line"
        constraints = [
            models.UniqueConstraint(fields=["purchase_order", "product"], name="po_line_product_uniq"),
            models.UniqueConstraint(fields=["id", "product"], name="po_line_id_product_uniq"),
            models.CheckConstraint(
                condition=Q(ordered_qty__gt=0, unit_cost__gte=0, received_qty__gte=0), name="po_line_values"
            ),
        ]
        indexes = [models.Index(fields=["product"])]

    @property
    def outstanding_qty(self):
        return max(self.ordered_qty - self.received_qty, 0)


class ReplenishmentRun(models.Model):
    parameters = models.JSONField()
    run_by = required("accounts.User", related_name="+")
    created_at = models.DateTimeField()
    idempotency_key = models.CharField(max_length=100, unique=True)
    request_hash = models.CharField(max_length=64)

    class Meta:
        db_table = "replenishment_run"
        ordering = ["-id"]


class Recommendation(models.Model):
    run = required(ReplenishmentRun, related_name="recommendations")
    product = required("catalog.Product", related_name="+")
    supplier = optional("suppliers.Supplier", related_name="+")
    lead_days = models.PositiveIntegerField()
    forecast_qty = models.DecimalField(max_digits=12, decimal_places=3)
    forecast_source = models.CharField(max_length=24)
    safety_stock = models.DecimalField(max_digits=12, decimal_places=3)
    available = models.DecimalField(max_digits=12, decimal_places=3)
    outstanding = models.DecimalField(max_digits=12, decimal_places=3)
    raw_qty = models.DecimalField(max_digits=12, decimal_places=3)
    suggested_qty = models.DecimalField(max_digits=12, decimal_places=3)
    flags = models.JSONField(default=list)
    po_line = models.ForeignKey(
        POLine, on_delete=models.SET_NULL, null=True, blank=True, related_name="recommendations"
    )

    class Meta:
        db_table = "recommendation"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["run", "product"], name="recommendation_per_product")
        ]

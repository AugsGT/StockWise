"""Stock tables. Further integrity rules are enforced by triggers (see the migrations)."""

from decimal import Decimal

from django.db import models
from django.db.models import F, Q


def required(model, **kwargs):
    return models.ForeignKey(model, on_delete=models.PROTECT, **kwargs)


def optional(model, **kwargs):
    return models.ForeignKey(model, on_delete=models.PROTECT, null=True, blank=True, **kwargs)


class GoodsReceipt(models.Model):
    PO, DIRECT, OPENING = "PO", "DIRECT", "OPENING"
    POSTED, REVERSED = "POSTED", "REVERSED"

    number = models.CharField(max_length=20, unique=True)
    supplier = optional("suppliers.Supplier", related_name="receipts")
    purchase_order = optional("procurement.PurchaseOrder", related_name="receipts")
    supplier_ref = models.CharField(max_length=80, blank=True)
    kind = models.CharField(max_length=10)
    status = models.CharField(max_length=10, default=POSTED)
    note = models.CharField(max_length=300, blank=True)
    received_at = models.DateTimeField()
    business_date = models.DateField()
    received_by = required("accounts.User", related_name="+")
    reversed_by = optional("accounts.User", related_name="+")
    reversed_at = models.DateTimeField(null=True, blank=True)
    reverse_reason = models.CharField(max_length=300, blank=True)
    idempotency_key = models.CharField(max_length=100, unique=True)
    request_hash = models.CharField(max_length=64)

    class Meta:
        db_table = "goods_receipt"
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(condition=Q(kind__in=["PO", "DIRECT", "OPENING"]), name="receipt_kind"),
            models.CheckConstraint(condition=Q(status__in=["POSTED", "REVERSED"]), name="receipt_status"),
            models.CheckConstraint(
                condition=Q(kind="PO", purchase_order__isnull=False) | (~Q(kind="PO") & Q(purchase_order__isnull=True)),
                name="receipt_order_link",
            ),
            models.CheckConstraint(condition=Q(kind="OPENING") | Q(supplier__isnull=False), name="receipt_supplier"),
            # A delivery reference can be used once per supplier, unless that receipt was reversed.
            models.UniqueConstraint(
                fields=["supplier", "supplier_ref"],
                condition=Q(status="POSTED") & ~Q(supplier_ref=""),
                name="receipt_supplier_ref_uniq",
            ),
        ]


class GoodsReceiptLine(models.Model):
    receipt = required(GoodsReceipt, related_name="lines")
    po_line = optional("procurement.POLine", related_name="receipt_lines")
    product = required("catalog.Product", related_name="+")
    qty = models.DecimalField(max_digits=12, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4)
    batch_number = models.CharField(max_length=60)
    mfg_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(null=True, blank=True)

    class Meta:
        db_table = "goods_receipt_line"
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(condition=Q(qty__gt=0, unit_cost__gte=0), name="receipt_line_values"),
            models.CheckConstraint(
                condition=Q(mfg_date__isnull=True) | Q(expiry_date__isnull=True) | Q(mfg_date__lte=F("expiry_date")),
                name="receipt_line_dates",
            ),
        ]


class Batch(models.Model):
    AVAILABLE, QUARANTINED = "AVAILABLE", "QUARANTINED"

    product = required("catalog.Product", related_name="batches")
    supplier = optional("suppliers.Supplier", related_name="+")
    receipt_line = models.OneToOneField(
        GoodsReceiptLine, on_delete=models.PROTECT, null=True, blank=True, related_name="batch"
    )
    parent_batch = optional("self", related_name="children")
    batch_number = models.CharField(max_length=60)
    mfg_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(null=True, blank=True)
    received_at = models.DateTimeField()
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4)
    qty_received = models.DecimalField(max_digits=12, decimal_places=3)
    qty_remaining = models.DecimalField(max_digits=12, decimal_places=3)
    hold_status = models.CharField(max_length=12, default=AVAILABLE)

    class Meta:
        db_table = "inventory_batch"
        ordering = ["id"]
        verbose_name_plural = "batches"
        constraints = [
            models.UniqueConstraint(fields=["id", "product"], name="batch_id_product_uniq"),
            models.CheckConstraint(condition=Q(qty_received__gt=0), name="batch_received_positive"),
            models.CheckConstraint(condition=Q(qty_remaining__gte=0), name="batch_remaining_non_negative"),
            models.CheckConstraint(condition=Q(unit_cost__gte=0), name="batch_cost_non_negative"),
            models.CheckConstraint(condition=Q(hold_status__in=["AVAILABLE", "QUARANTINED"]), name="batch_hold_status"),
            models.CheckConstraint(
                condition=Q(receipt_line__isnull=True) | Q(parent_batch__isnull=True), name="batch_one_origin"
            ),
        ]
        indexes = [
            models.Index(
                fields=["product", "expiry_date", "received_at", "id"],
                condition=Q(qty_remaining__gt=0), name="batch_fefo_idx",
            ),
            models.Index(fields=["expiry_date"], condition=Q(qty_remaining__gt=0), name="batch_expiry_idx"),
        ]

    def __str__(self):
        return self.batch_number


class WastageRecord(models.Model):
    WASTAGE, EXPIRY = "WASTAGE", "EXPIRY"
    REASONS = ["EXPIRED", "DAMAGED", "SPOILED", "THEFT", "RETURN_DISPOSED", "OTHER"]

    batch = required(Batch, related_name="wastage")
    qty = models.DecimalField(max_digits=12, decimal_places=3)
    kind = models.CharField(max_length=10)
    reason_code = models.CharField(max_length=20)
    notes = models.CharField(max_length=300, blank=True)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4)
    recorded_by = required("accounts.User", related_name="+")
    approved_by = optional("accounts.User", related_name="+")
    business_date = models.DateField()
    created_at = models.DateTimeField()
    return_line = models.OneToOneField(
        "sales.SaleReturnLine", on_delete=models.PROTECT, null=True, blank=True, related_name="wastage"
    )
    idempotency_key = models.CharField(max_length=100, unique=True)
    request_hash = models.CharField(max_length=64)

    class Meta:
        db_table = "wastage_record"
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(condition=Q(qty__gt=0), name="wastage_qty_positive"),
            models.CheckConstraint(condition=Q(kind__in=["WASTAGE", "EXPIRY"]), name="wastage_kind"),
            models.CheckConstraint(
                condition=Q(reason_code__in=["EXPIRED", "DAMAGED", "SPOILED", "THEFT", "RETURN_DISPOSED", "OTHER"]),
                name="wastage_reason",
            ),
        ]
        indexes = [models.Index(fields=["business_date"])]

    @property
    def value(self):
        return (self.qty * self.unit_cost).quantize(Decimal("0.01"))


class StockAdjustment(models.Model):
    batch = required(Batch, related_name="adjustments")
    qty = models.DecimalField(max_digits=12, decimal_places=3)
    reason = models.CharField(max_length=300)
    recorded_by = required("accounts.User", related_name="+")
    business_date = models.DateField()
    created_at = models.DateTimeField()
    idempotency_key = models.CharField(max_length=100, unique=True)
    request_hash = models.CharField(max_length=64)

    class Meta:
        db_table = "stock_adjustment"
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(condition=~Q(qty=0), name="adjustment_non_zero"),
            models.CheckConstraint(condition=~Q(reason=""), name="adjustment_reason"),
        ]


class StockMovement(models.Model):
    """The append-only ledger. Written only by inventory.ledger.post_movement."""

    batch = required(Batch, related_name="movements")
    product = required("catalog.Product", related_name="+")
    movement_type = models.CharField(max_length=20)
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    balance_after = models.DecimalField(max_digits=12, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4)
    occurred_at = models.DateTimeField()
    business_date = models.DateField()
    actor = required("accounts.User", related_name="+")
    # Exactly one of the following is set.
    receipt_line = optional(GoodsReceiptLine, related_name="movements")
    allocation = optional("sales.SaleAllocation", related_name="movements")
    return_line = optional("sales.SaleReturnLine", related_name="movements")
    wastage = optional(WastageRecord, related_name="movements")
    adjustment = optional(StockAdjustment, related_name="movements")
    stocktake_line = optional("stocktake.StocktakeLine", related_name="movements")

    class Meta:
        db_table = "stock_movement"
        ordering = ["id"]
        indexes = [
            models.Index(fields=["batch", "id"]),
            models.Index(fields=["product", "business_date"]),
        ]

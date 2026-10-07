from django.db import models
from django.db.models import Q

from apps.inventory.models import optional, required


class StocktakeSession(models.Model):
    OPEN, SUBMITTED, APPROVED, CANCELLED = "OPEN", "SUBMITTED", "APPROVED", "CANCELLED"
    ACTIVE = [OPEN, SUBMITTED]

    name = models.CharField(max_length=100)
    category = optional("catalog.Category", related_name="+")
    status = models.CharField(max_length=10, default=OPEN)
    started_by = required("accounts.User", related_name="+")
    started_at = models.DateTimeField()
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_by = optional("accounts.User", related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "stocktake_session"
        ordering = ["-id"]
        verbose_name = "stocktake"
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["OPEN", "SUBMITTED", "APPROVED", "CANCELLED"]), name="stocktake_status"
            )
        ]


class StocktakeLine(models.Model):
    PENDING, ACCEPT, REJECT, RECOUNT = "PENDING", "ACCEPT", "REJECT", "RECOUNT"

    session = required(StocktakeSession, related_name="lines")
    product = required("catalog.Product", related_name="+")
    # Empty only for a found batch that has not been approved yet.
    batch = optional("inventory.Batch", related_name="stocktake_lines")
    expected_at_start = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    expected_at_count = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    counted_qty = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    counted_by = optional("accounts.User", related_name="+")
    counted_at = models.DateTimeField(null=True, blank=True)
    decision = models.CharField(max_length=8, default=PENDING)
    reason = models.CharField(max_length=300, blank=True)
    # Details of a batch found on the shelf that the system did not know.
    found = models.BooleanField(default=False)
    found_batch_number = models.CharField(max_length=60, blank=True)
    found_expiry_date = models.DateField(null=True, blank=True)

    class Meta:
        db_table = "stocktake_line"
        ordering = ["product__name", "id"]
        constraints = [
            models.UniqueConstraint(fields=["session", "batch"], name="stocktake_line_batch_uniq"),
            models.CheckConstraint(condition=Q(counted_qty__isnull=True) | Q(counted_qty__gte=0), name="stocktake_count"),
            models.CheckConstraint(
                condition=Q(decision__in=["PENDING", "ACCEPT", "REJECT", "RECOUNT"]), name="stocktake_decision"
            ),
        ]

    @property
    def variance(self):
        if self.counted_qty is None or self.expected_at_count is None:
            return None
        return self.counted_qty - self.expected_at_count

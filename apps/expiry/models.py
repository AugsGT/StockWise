from django.db import models
from django.db.models import Q

from apps.inventory.models import optional, required


class ExpiryAlert(models.Model):
    OPEN, CLOSED = "OPEN", "CLOSED"
    DECISIONS = ["DISCOUNT", "SELL", "DISPOSE", "NONE"]

    batch = required("inventory.Batch", related_name="alerts")
    threshold_days = models.PositiveIntegerField()  # 0 means expired
    days_left = models.IntegerField()
    risk_level = models.CharField(max_length=8)
    excess_qty = models.DecimalField(max_digits=12, decimal_places=3, null=True)
    status = models.CharField(max_length=8, default=OPEN)
    decision = models.CharField(max_length=10, blank=True)
    decided_by = optional("accounts.User", related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField()

    class Meta:
        db_table = "expiry_alert"
        ordering = ["days_left", "id"]
        constraints = [
            models.UniqueConstraint(fields=["batch", "threshold_days"], name="alert_per_threshold"),
            models.CheckConstraint(condition=Q(status__in=["OPEN", "CLOSED"]), name="alert_status"),
        ]

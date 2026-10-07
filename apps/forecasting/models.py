from django.db import models
from django.db.models import Q


class DailyProductStat(models.Model):
    """One product's figures for one day. Derived from the ledger and sales; safe to rebuild."""

    date = models.DateField()
    product = models.ForeignKey("catalog.Product", on_delete=models.PROTECT, related_name="+")
    units_sold = models.DecimalField(max_digits=12, decimal_places=3)
    units_returned = models.DecimalField(max_digits=12, decimal_places=3)
    revenue = models.DecimalField(max_digits=12, decimal_places=2)
    refunds = models.DecimalField(max_digits=12, decimal_places=2)
    discounted_units = models.DecimalField(max_digits=12, decimal_places=3)
    avg_price = models.DecimalField(max_digits=12, decimal_places=2, null=True)
    opening_stock = models.DecimalField(max_digits=12, decimal_places=3)
    closing_stock = models.DecimalField(max_digits=12, decimal_places=3)
    was_out_of_stock = models.BooleanField()
    data_source = models.CharField(max_length=10)

    class Meta:
        db_table = "daily_product_stat"
        ordering = ["date", "product_id"]
        constraints = [models.UniqueConstraint(fields=["date", "product"], name="daily_stat_uniq")]
        indexes = [models.Index(fields=["product", "date"])]


class ModelRun(models.Model):
    CANDIDATE, ACTIVE, REJECTED, RETIRED = "CANDIDATE", "ACTIVE", "REJECTED", "RETIRED"
    STORE, PUBLIC, SYNTHETIC = "STORE", "PUBLIC", "SYNTHETIC"

    model_name = models.CharField(max_length=40)
    version = models.CharField(max_length=40, unique=True)
    trained_at = models.DateTimeField()
    data_source = models.CharField(max_length=10)
    data_from = models.DateField()
    data_to = models.DateField()
    parameters = models.JSONField()
    metrics = models.JSONField()
    artifact = models.TextField(blank=True)  # the saved model as text
    status = models.CharField(max_length=10, default=CANDIDATE)

    class Meta:
        db_table = "model_run"
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(fields=["status"], condition=Q(status="ACTIVE"), name="one_active_model"),
            models.CheckConstraint(condition=~Q(status="ACTIVE") | Q(data_source="STORE"), name="only_store_models_active"),
            models.CheckConstraint(
                condition=Q(status__in=["CANDIDATE", "ACTIVE", "REJECTED", "RETIRED"]), name="model_run_status"
            ),
            models.CheckConstraint(condition=Q(data_source__in=["STORE", "PUBLIC", "SYNTHETIC"]), name="model_run_source"),
        ]


class Forecast(models.Model):
    model_run = models.ForeignKey(ModelRun, on_delete=models.PROTECT, related_name="forecasts")
    product = models.ForeignKey("catalog.Product", on_delete=models.PROTECT, related_name="+")
    target_date = models.DateField()
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    generated_on = models.DateField()

    class Meta:
        db_table = "forecast"
        ordering = ["target_date", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["model_run", "product", "target_date", "generated_on"], name="forecast_uniq"
            ),
            models.CheckConstraint(condition=Q(quantity__gte=0), name="forecast_non_negative"),
        ]
        indexes = [models.Index(fields=["product", "target_date"])]

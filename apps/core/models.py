from django.db import models


class Setting(models.Model):
    """A business setting changed by an administrator. Defaults live in config_values.py."""

    key = models.CharField(max_length=60, unique=True)
    value = models.JSONField()
    updated_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "setting"


class JobRun(models.Model):
    name = models.CharField(max_length=60)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True)
    outcome = models.CharField(max_length=10, default="RUNNING")
    message = models.TextField(blank=True)

    class Meta:
        db_table = "job_run"
        ordering = ["-id"]
        indexes = [models.Index(fields=["name", "-started_at"])]

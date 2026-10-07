from django.db import models
from django.db.models import Q


class Message(models.Model):
    """One chat turn. "Clear" archives the turns so they are no longer sent as history."""

    user = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    role = models.CharField(max_length=10)  # user or assistant
    content = models.TextField()
    tool_results = models.JSONField(default=list)
    provider = models.CharField(max_length=20, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    archived = models.BooleanField(default=False)

    class Meta:
        db_table = "assistant_message"
        ordering = ["id"]


class ToolCall(models.Model):
    user = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    channel = models.CharField(max_length=10)
    tool = models.CharField(max_length=60)
    arguments = models.JSONField()
    result = models.JSONField(null=True)
    error_code = models.CharField(max_length=40, blank=True)
    duration_ms = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "assistant_tool_call"
        ordering = ["-id"]


class AssistantRun(models.Model):
    """How one answer was reached, for examining a wrong one. Rows are only added."""

    message = models.OneToOneField(Message, on_delete=models.PROTECT, related_name="run")
    user = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    provider = models.CharField(max_length=20)
    # Model, prompt hash, messages sent, each reply and tool result as seen, stop reason, time.
    trace = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "assistant_run"
        ordering = ["-id"]


class PendingAction(models.Model):
    """A change proposed by the assistant, waiting for the user to confirm it."""

    PENDING, CONFIRMED, REJECTED, EXPIRED = "PENDING", "CONFIRMED", "REJECTED", "EXPIRED"

    user = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    tool = models.CharField(max_length=60)
    arguments = models.JSONField()
    preview = models.JSONField()
    status = models.CharField(max_length=10, default=PENDING)
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    result_po = models.OneToOneField(
        "procurement.PurchaseOrder", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "pending_action"
        ordering = ["-id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["PENDING", "CONFIRMED", "REJECTED", "EXPIRED"]), name="pending_status"
            )
        ]

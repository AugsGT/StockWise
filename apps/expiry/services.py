from datetime import timedelta

from django.db import transaction

from apps.accounts.roles import require
from apps.audit.services import record
from apps.core import clock, config_values, values
from apps.core.errors import Conflict, get_or_404
from apps.expiry import calculations
from apps.expiry.models import ExpiryAlert
from apps.forecasting import demand
from apps.inventory import fefo
from apps.inventory.models import Batch


def risk_for_products(product_ids, today=None):
    """{batch_id: {excess, level, source, value_at_risk}} for sellable batches."""
    today = today or clock.today()
    product_ids = list(product_ids)
    forecasts = demand.for_products(product_ids, today)
    high = config_values.get("expiry_risk_high")
    medium = config_values.get("expiry_risk_medium")
    grouped = {}
    for batch in fefo.sellable(today).filter(product_id__in=product_ids).order_by(*fefo.ORDER):
        grouped.setdefault(batch.product_id, []).append(batch)
    result = {}
    for product_id, batches in grouped.items():
        expected = forecasts[product_id]
        through = None if expected.source == demand.INSUFFICIENT else expected.over
        inputs = [
            (b.qty_remaining, (b.expiry_date - today).days if b.expiry_date else None) for b in batches
        ]
        for batch, (excess, level) in zip(batches, calculations.assess(inputs, through, high, medium)):
            result[batch.id] = {
                "excess": excess,
                "level": level,
                "source": expected.source,
                "value_at_risk": None if excess is None else values.money(excess * batch.unit_cost),
            }
    return result


@transaction.atomic
def run_check(actor=None):
    """Raises one alert per batch and threshold. Safe to run again. Changes no stock."""
    if actor is not None:
        require(actor, "expiry.manage")
    today = clock.today()
    thresholds = sorted(config_values.get("expiry_alert_days"))
    batches = list(Batch.objects.filter(
        qty_remaining__gt=0, expiry_date__isnull=False,
        expiry_date__lte=today + timedelta(days=thresholds[-1]),
    ))
    risks = risk_for_products({b.product_id for b in batches}, today)
    created = 0
    for batch in batches:
        days_left = (batch.expiry_date - today).days
        # 0 means expired; otherwise the tightest threshold crossed.
        threshold = 0 if days_left < 0 else next(t for t in thresholds if days_left <= t)
        if days_left < 0:
            level, excess = calculations.HIGH, batch.qty_remaining
        else:
            risk = risks.get(batch.id, {})
            level, excess = risk.get("level", calculations.UNKNOWN), risk.get("excess")
        alert, is_new = ExpiryAlert.objects.get_or_create(
            batch=batch, threshold_days=threshold,
            defaults={"days_left": days_left, "risk_level": level, "excess_qty": excess, "created_at": clock.now()},
        )
        if is_new:
            created += 1
            batch.alerts.filter(status=ExpiryAlert.OPEN).exclude(id=alert.id).update(
                status=ExpiryAlert.CLOSED, note="Replaced by a more urgent alert."
            )
        elif alert.status == ExpiryAlert.OPEN:
            alert.days_left, alert.risk_level, alert.excess_qty = days_left, level, excess
            alert.save(update_fields=["days_left", "risk_level", "excess_qty"])
    ExpiryAlert.objects.filter(status=ExpiryAlert.OPEN, batch__qty_remaining=0).update(
        status=ExpiryAlert.CLOSED, note="Batch has no stock left."
    )
    record(actor, "expiry.check_run", after={"batches": len(batches), "new_alerts": created})
    return {"batches": len(batches), "new_alerts": created}


@transaction.atomic
def decide(actor, alert_id, decision, note=""):
    """Records a manager's decision. Disposal itself is recorded separately as wastage."""
    require(actor, "expiry.manage")
    values.choice(decision, "decision", ExpiryAlert.DECISIONS)
    alert = get_or_404(ExpiryAlert.objects.select_for_update(), id=alert_id)
    if alert.status != ExpiryAlert.OPEN:
        raise Conflict("This alert is already closed.")
    alert.status = ExpiryAlert.CLOSED
    alert.decision = decision
    alert.decided_by = actor
    alert.decided_at = clock.now()
    alert.note = values.text(note, "note", 300)
    alert.save()
    record(actor, "expiry.alert_decided", alert, reason=alert.note, after={"decision": decision})
    return alert

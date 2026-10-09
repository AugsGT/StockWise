"""Expected demand used by reordering and expiry risk.

The active model's forecast is used when it is fresh; otherwise the moving average of
the last 28 days on which the product was in stock.
"""

from datetime import timedelta
from decimal import Decimal

from apps.core import clock, config_values
from apps.forecasting import stats
from apps.forecasting.models import Forecast, ModelRun

WINDOW = 28
MIN_VALID_DAYS = 14
# How far back to look for 28 in-stock days.
LOOKBACK_DAYS = 120

MODEL, MOVING_AVERAGE, INSUFFICIENT = "MODEL", "MOVING_AVERAGE", "INSUFFICIENT_HISTORY"


class Demand:
    """Daily expected demand of one product, starting today."""

    def __init__(self, source, daily=(), average=Decimal("0")):
        self.source = source
        self.daily = list(daily)  # model values for today onwards
        self.average = average

    def over(self, days):
        """Total demand of the next `days` days, today included."""
        days = max(days, 0)
        known = self.daily[:days]
        return (sum(known, Decimal("0")) + self.average * (days - len(known))).quantize(Decimal("0.001"))


def moving_averages(product_ids, today=None):
    """{product_id: average daily units sold, or None with too little history}."""
    today = today or clock.today()
    rows = stats.compute(product_ids, start=today - timedelta(days=LOOKBACK_DAYS), end=today - timedelta(days=1))
    valid = {}
    for row in rows:
        if not row.was_out_of_stock:
            valid.setdefault(row.product_id, []).append(row.units_sold)
    result = {}
    for product_id in product_ids:
        recent = valid.get(product_id, [])[-WINDOW:]
        result[product_id] = sum(recent) / len(recent) if len(recent) >= MIN_VALID_DAYS else None
    return result


def model_forecasts(product_ids, today=None):
    """{product_id: [quantity per day from today]} from the active model, if fresh."""
    today = today or clock.today()
    run = ModelRun.objects.filter(status=ModelRun.ACTIVE).first()
    if run is None:
        return {}
    oldest = today - timedelta(days=config_values.get("forecast_stale_days"))
    rows = Forecast.objects.filter(
        model_run=run, product_id__in=product_ids, target_date__gte=today,
        generated_on__gte=oldest, generated_on__lte=today,
    ).order_by("generated_on", "target_date")
    latest = {}
    for row in rows:
        entry = latest.get(row.product_id)
        if entry is None or entry[0] != row.generated_on:
            entry = latest[row.product_id] = (row.generated_on, [])
        entry[1].append((row.target_date, row.quantity))
    result = {}
    for product_id, (_, values) in latest.items():
        # Only an unbroken run of days starting today or tomorrow is usable.
        first = values[0][0]
        dates_ok = all(date == first + timedelta(days=i) for i, (date, _) in enumerate(values))
        if first <= today + timedelta(days=1) and dates_ok:
            result[product_id] = [quantity for _, quantity in values]
    return result


def for_products(product_ids, today=None):
    """{product_id: Demand}."""
    product_ids = list(product_ids)
    today = today or clock.today()
    forecasts = model_forecasts(product_ids, today)
    averages = moving_averages([p for p in product_ids if p not in forecasts], today)
    result = {}
    for product_id in product_ids:
        if product_id in forecasts:
            daily = forecasts[product_id]
            result[product_id] = Demand(MODEL, daily, sum(daily) / len(daily))
        elif averages[product_id] is not None:
            result[product_id] = Demand(MOVING_AVERAGE, average=averages[product_id])
        else:
            result[product_id] = Demand(INSUFFICIENT)
    return result

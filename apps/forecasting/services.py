"""Training on the store's data, daily forecasts, model switching and monitoring."""

from datetime import timedelta
from decimal import Decimal

import numpy as np
from django.db import transaction

from apps.accounts.roles import require
from apps.audit.services import record
from apps.catalog.models import Product
from apps.core import clock, config_values
from apps.core.errors import ServiceError, get_or_404
from apps.forecasting import backtest, forecasters, metrics, simulation, stats
from apps.forecasting.models import Forecast, ModelRun
from apps.forecasting.series import from_store
from apps.inventory.models import Batch
from apps.suppliers.models import SupplierProduct

# 26 weeks of store history before a model is trained (docs/evaluation/AI_EVALUATION_PLAN.md section 3.4).
MIN_TRAINING_DAYS = 182
MODEL_NAME = "lightgbm"
# Used when a product has no expiry dates: stock effectively never expires.
NO_EXPIRY = 3650
MONITORED_WEEKS = 4


def store_scenarios(series, test_start):
    """Simulation inputs from the store's own records. One case, no invented variations."""
    ids = series.keys
    n = len(ids)
    products = Product.objects.select_related("unit").in_bulk(ids)
    links = {
        link.product_id: link
        for link in SupplierProduct.objects.filter(product_id__in=ids, is_preferred=True)
        .select_related("supplier")
    }
    shelf = {}
    dated = Batch.objects.filter(product_id__in=ids, expiry_date__isnull=False, parent_batch__isnull=True)
    for product_id, expiry, received in dated.values_list("product_id", "expiry_date", "received_at"):
        shelf.setdefault(product_id, []).append((expiry - received.date()).days + 1)
    opening = {
        row.product_id: float(row.closing_stock)
        for row in stats.compute(ids, start=series.dates[test_start - 1], end=series.dates[test_start - 1])
    }
    default_lead = config_values.get("default_lead_time_days")

    lead, life, start, safety, minimum, multiple, cost = (np.zeros(n) for _ in range(7))
    for i, product_id in enumerate(ids):
        product, link = products[product_id], links.get(product_id)
        days = None
        if link:
            days = link.lead_time_days
            if days is None:
                days = link.supplier.default_lead_time_days
        lead[i] = max(1, default_lead if days is None else days)
        life[i] = max(1, int(np.median(shelf[product_id]))) if product_id in shelf else NO_EXPIRY
        start[i] = opening.get(product_id, 0)
        safety[i] = float(product.safety_stock)
        minimum[i] = float(link.min_order_qty) if link else 0
        multiple[i] = float(link.order_multiple) if link else 10.0 ** -product.unit.decimal_places
        cost[i] = float(link.unit_cost if link else product.default_cost)
    inputs = simulation.Inputs(lead, life, start, safety, minimum, multiple, cost)
    assumptions = {
        "lead_days": ["per product", "recorded supplier setting, else store default"],
        "shelf_life_days": ["per product", "recorded: median expiry minus receipt date"],
        "start_stock": ["per product", "recorded balance"],
        "safety_stock": ["per product", "recorded product setting"],
        "pack_and_minimum": ["per product", "recorded supplier link"],
        "delivery": ["on time and complete", "assumed"],
        "unmet_demand": ["lost", "assumed"],
        "issue_order": ["oldest expiry first", "assumed"],
    }
    return [("store inputs", inputs, assumptions)]


def _compare_with_active(active, cache, report):
    """A new model must not be worse than the active one on the recent validation weeks."""
    import lightgbm as lgb

    booster = lgb.Booster(model_str=active.artifact)
    validation, _ = backtest.origins(cache.series.days)
    actual, forecast = [], []
    for t in validation:
        window = cache.series.units[:, t + 1: t + 1 + forecasters.HORIZON].copy()
        window[np.isnan(forecasters.moving_average(cache.series, t))] = np.nan
        actual.append(window)
        forecast.append(forecasters.predict(booster, cache, t))
    theirs = metrics.lead_time_wape(np.vstack(actual), np.vstack(forecast), backtest.LEAD_DAYS)
    ours = report["validation"][report["chosen_objective"]]["lead_time_wape"]
    return {
        "active_version": active.version, "active_lead_time_wape": theirs,
        "candidate_lead_time_wape": ours,
        "not_worse": theirs is None or (ours is not None and ours <= theirs),
    }


def train_store():
    """Backtests, decides and saves one model run. Raises NotEnoughData."""
    series = from_store()
    days = series.days if series else 0
    if days < MIN_TRAINING_DAYS:
        raise backtest.NotEnoughData(
            f"{days} days of history; {MIN_TRAINING_DAYS} (26 weeks) are needed before training."
        )
    report = backtest.run(series, "S", store_scenarios)
    report["censoring"] = backtest.censoring_check(series)
    source = stats.data_source()
    report["data"]["source"] = source

    cache = forecasters.Features(series)
    active = ModelRun.objects.filter(status=ModelRun.ACTIVE).first()
    passed = report["gate"]["passed"]
    if active:
        report["against_active"] = _compare_with_active(active, cache, report)
        passed = passed and report["against_active"]["not_worse"]
    booster = forecasters.train(cache, series.days - 1, report["chosen_objective"])
    return save_run(series, report, booster, source, activate=passed)


@transaction.atomic
def save_run(series, report, booster, source, activate=False):
    """Only a model trained and passed on real store data is ever activated."""
    now = clock.now()
    if source != ModelRun.STORE:
        status = ModelRun.CANDIDATE
    elif activate:
        status = ModelRun.ACTIVE
        for previous in ModelRun.objects.select_for_update().filter(status=ModelRun.ACTIVE):
            previous.status = ModelRun.RETIRED
            previous.save(update_fields=["status"])
    else:
        status = ModelRun.REJECTED
    run = ModelRun.objects.create(
        model_name=MODEL_NAME,
        version=f"{source.lower()}-{now:%Y%m%d%H%M%S%f}",
        trained_at=now,
        data_source=source,
        data_from=series.dates[0],
        data_to=series.dates[-1],
        parameters={
            "objective": report["chosen_objective"], "baseline": report["baseline"],
            "fallback_groups": report["fallback_groups"],
            "volume_thresholds": report["volume_thresholds"],
        },
        metrics=report,
        artifact=booster.model_to_string(),
        status=status,
    )
    record(None, "model.trained", run, after={"status": status, "data_source": source})
    return run


@transaction.atomic
def generate_forecasts():
    """Stores the active model's forecast for today and the following days. Returns a count."""
    import lightgbm as lgb

    run = ModelRun.objects.select_for_update().filter(status=ModelRun.ACTIVE).first()
    series = from_store()
    if run is None or series is None:
        return 0
    today = clock.today()
    cache = forecasters.Features(series)
    t = series.days - 1
    predicted = forecasters.predict(lgb.Booster(model_str=run.artifact), cache, t)
    base = forecasters.baselines(series, t)
    means, _ = backtest.volume_thresholds(series, series.days)
    groups = backtest.group_of(means, run.parameters["volume_thresholds"])
    known = ~np.isnan(base["B1"][:, 0])

    rows = []
    for i, product_id in enumerate(series.keys):
        if not known[i]:
            continue
        values = predicted[i]
        if backtest.GROUPS[groups[i]] in run.parameters["fallback_groups"]:
            values = base[run.parameters["baseline"]][i]
        for h, value in enumerate(values):
            rows.append(Forecast(
                model_run=run, product_id=product_id, target_date=today + timedelta(days=h),
                quantity=Decimal(str(round(float(value), 3))), generated_on=today,
            ))
    Forecast.objects.filter(model_run=run, generated_on=today).delete()
    Forecast.objects.bulk_create(rows, batch_size=1000)
    return len(rows)


@transaction.atomic
def retire(actor, run_id):
    """A manager switches the active model off; the moving average takes over."""
    require(actor, "po.approve")
    run = get_or_404(ModelRun.objects.select_for_update(), id=run_id)
    if run.status != ModelRun.ACTIVE:
        raise ServiceError("Only the active model can be switched off.")
    run.status = ModelRun.RETIRED
    run.save(update_fields=["status"])
    record(actor, "model.retired", run, before={"status": ModelRun.ACTIVE}, after={"status": run.status})
    return run


def monitoring():
    """The active model against the moving average over the last complete weeks."""
    run = ModelRun.objects.filter(status=ModelRun.ACTIVE).first()
    if run is None:
        return None
    series = from_store()
    if series is None:
        return None
    end = series.dates[-1]
    start = end - timedelta(days=7 * MONITORED_WEEKS - 1)
    latest = {}
    stored = Forecast.objects.filter(model_run=run, target_date__range=(start, end))
    for row in stored.order_by("generated_on"):
        if row.generated_on <= row.target_date:
            latest[(row.product_id, row.target_date)] = row

    index = {key: i for i, key in enumerate(series.keys)}
    averages = {}
    weeks = [{"start": start + timedelta(days=7 * k), "days": 0, "sold": 0.0, "model": 0.0, "baseline": 0.0}
             for k in range(MONITORED_WEEKS)]
    for (product_id, day), row in latest.items():
        i = index.get(product_id)
        d = (day - series.dates[0]).days
        # The baseline gets the same information the forecast had.
        t = (row.generated_on - series.dates[0]).days - 1
        if i is None or d < 0 or t < 0 or np.isnan(series.units[i, d]):
            continue
        if t not in averages:
            averages[t] = forecasters.moving_average(series, t)
        average = averages[t][i]
        if np.isnan(average):
            continue
        actual = float(series.units[i, d])
        week = weeks[(day - start).days // 7]
        week["days"] += 1
        week["sold"] += actual
        week["model"] += abs(float(row.quantity) - actual)
        week["baseline"] += abs(average - actual)
    for week in weeks:
        sold = week["sold"]
        week["model_wape"] = week["model"] / sold if sold else None
        week["baseline_wape"] = week["baseline"] / sold if sold else None
    alert = all(w["model_wape"] is not None and w["baseline_wape"] < w["model_wape"] for w in weeks)
    return {"run": run, "weeks": weeks, "alert": alert}

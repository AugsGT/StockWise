"""Forecasting: no leakage, hand-checked calculations, gates and model switching."""

from contextlib import contextmanager
from datetime import date, datetime, time, timedelta

import numpy as np
import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.core import clock, demo
from apps.core.errors import PermissionDenied, ServiceError
from apps.core.models import JobRun
from apps.forecasting import backtest, demand, forecasters, metrics, public, report, services, simulation, stats
from apps.forecasting.models import Forecast, ModelRun
from apps.forecasting.series import empty, from_store
from apps.sales import returns, services as sales
from tests.conftest import key


@contextmanager
def days_ago(number):
    """Runs the block at midday, `number` days in the past."""
    moment = timezone.make_aware(datetime.combine(timezone.localdate() - timedelta(days=number), time(12)))
    with clock.freeze(moment):
        yield


def weekly_series(count=6, days=100, seed=1):
    """Made-up sales with a weekly pattern."""
    generator = np.random.default_rng(seed)
    dates = [date(2025, 1, 1) + timedelta(days=i) for i in range(days)]
    series = empty([f"s{i}" for i in range(count)], dates, [i % 2 for i in range(count)])
    pattern = np.array([3, 4, 5, 6, 9, 12, 8])
    for i in range(count):
        series.units[i] = generator.poisson(pattern[[d.weekday() for d in dates]] * (i + 1) / 2)
    series.units[generator.random(series.units.shape) < 0.05] = np.nan  # stockout days
    return series


# ------------------------------------------------------------------ calculations
def test_baselines_by_hand():
    series = weekly_series(count=1, days=60)
    series.units[0] = np.arange(60, dtype=float)
    series.units[0, 59] = np.nan
    t = 59
    # The last 28 usable days are 31..58.
    assert forecasters.moving_average(series, t)[0] == pytest.approx(np.mean(range(31, 59)))
    # One day ahead is day 60; the same weekday is 53, 46, 39, 32.
    first = forecasters.moving_average(series, t)
    assert forecasters.same_weekday(series, t, 1, first)[0] == pytest.approx(np.mean([53, 46, 39, 32]))
    # Seven days ahead is day 66; day 59 is unusable, so 52, 45, 38, 31.
    assert forecasters.same_weekday(series, t, 7, first)[0] == pytest.approx(np.mean([52, 45, 38, 31]))


def test_baseline_needs_fourteen_usable_days():
    series = weekly_series(count=1, days=30)
    series.units[0, 13:] = np.nan
    assert np.isnan(forecasters.moving_average(series, 29)[0])


def test_metrics_by_hand():
    result = metrics.score(np.array([2.0, 4.0]), np.array([3.0, 2.0]))
    assert result["mae"] == 1.5 and result["rmse"] == pytest.approx(np.sqrt(2.5))
    assert result["wape"] == 0.5 and result["bias"] == pytest.approx(-1 / 6)
    assert metrics.score(np.array([0.0]), np.array([1.0]))["wape"] is None
    actual = np.array([[1.0, np.nan, 3.0, 100.0]])
    forecast = np.array([[2.0, 50.0, 1.0, 0.0]])
    # Three days ahead, skipping the unusable one: sold 4, expected 3.
    assert metrics.lead_time_wape(actual, forecast, 3) == pytest.approx(0.25)


def _inputs(**values):
    base = {"lead": 1, "shelf_life": 2, "start_stock": 0, "safety": 0, "min_order": 0, "multiple": 0.001}
    base.update(values)
    return simulation.Inputs(**{name: np.array([value]) for name, value in base.items()})


def test_simulation_by_hand():
    demand_days = np.array([[5.0, 5.0, 5.0]])
    forecasts = [np.full((1, 7), 5.0)] * 3
    result = simulation.simulate(demand_days, forecasts, _inputs(start_stock=5))
    # Day 0 sells the 5 and orders 10; each later day sells 5 and keeps 5.
    assert result["fill_rate"] == 1 and result["stockout_days"] == 0
    assert result["average_inventory"] == pytest.approx(10 / 3)
    assert result["expired_units"] == 0 and result["orders"] == 3


def test_simulation_expiry_and_lost_sales():
    forecasts = [np.zeros((1, 7))] * 3
    result = simulation.simulate(
        np.array([[2.0, 1.0, np.nan]]), forecasts, _inputs(start_stock=10, shelf_life=1)
    )
    assert result["expired_units"] == 8 and result["stockout_days"] == 1
    assert result["fill_rate"] == pytest.approx(2 / 3)


# ------------------------------------------------------------------ no leakage
def test_models_see_nothing_after_the_origin():
    series = weekly_series()
    origin = 80
    cache = forecasters.Features(series)
    before = backtest._fold(cache, origin, ["poisson"])
    changed = weekly_series()
    changed.units[:, origin + 1:] = 999
    changed.price[:, origin + 1:] = 999
    changed.discounted[:, origin + 1:] = 1
    after = backtest._fold(forecasters.Features(changed), origin, ["poisson"])
    for name, values in before.forecasts.items():
        np.testing.assert_array_equal(values, after.forecasts[name], err_msg=name)


def test_later_events_do_not_change_earlier_figures(shop):
    milk = shop.product(restock_returns=True)
    with days_ago(30):
        shop.stocked(milk, 500, expiry=200)
    for number in range(29, 9, -1):
        with days_ago(number):
            sale = shop.sell(milk, 2 + number % 3)
    cutoff = clock.today() - timedelta(days=10)
    earlier = [(r.date, r.units_sold, r.closing_stock, r.was_out_of_stock) for r in stats.compute(end=cutoff)]
    before = from_store(end=cutoff)
    features = forecasters.features(before, before.days - 1, 1)

    # Afterwards: a return of an old sale, a cancellation, a new delivery and more sales.
    returns.create_return(
        shop.manager, sale.id, reason="late", refund_method="CASH", idempotency_key=key(),
        lines=[{"sale_line_id": sale.lines.get().id, "qty": "1", "disposition": "RESTOCK", "intact": True}],
    )
    sales.cancel_sale(shop.manager, shop.sell(milk, 3).id, "mistake")
    shop.stocked(milk, 5)
    shop.sell(milk, 1)

    assert [
        (r.date, r.units_sold, r.closing_stock, r.was_out_of_stock) for r in stats.compute(end=cutoff)
    ] == earlier
    after = from_store(end=cutoff)
    np.testing.assert_array_equal(before.units, after.units)
    np.testing.assert_array_equal(features, forecasters.features(after, after.days - 1, 1))


def test_stockout_days_are_left_out(shop):
    with days_ago(6):
        milk = shop.product()  # active from here on, so quiet days count
    with days_ago(5):
        shop.stocked(milk, 3, expiry=200)
    with days_ago(4):
        shop.sell(milk, 3)
    with days_ago(2):
        shop.stocked(milk, 10, expiry=200)
    series = from_store()
    # Day of the sell-out, the empty day, and the day that opened empty are all excluded.
    assert np.isnan(series.units[0]).tolist() == [True, True, True, True, False]
    assert series.excluded_stockout_days == 4


# ------------------------------------------------------------------ backtest and gates
def test_backtest_and_report():
    series = weekly_series()
    result = backtest.run(series, "P", public.scenarios)
    validation, test = backtest.origins(series.days)
    assert test[-1] + forecasters.HORIZON == series.days - 1
    assert validation[-1] + forecasters.HORIZON <= test[0]
    assert result["baseline"] in ("B1", "B2") and result["chosen_objective"] in forecasters.OBJECTIVES
    # Every model is scored on identical rows.
    assert len({values["rows"] for values in result["test"].values()}) == 1
    assert len(result["simulation"]) == 9
    result["censoring"] = backtest.censoring_check(series)
    text = report.markdown(result, "PUBLIC")
    assert text.startswith("# Public data: not this store's performance")
    assert "assumed" in text
    # The same data gives the same numbers.
    assert backtest.run(weekly_series(), "P", public.scenarios)["test"] == result["test"]


def test_too_little_data_is_refused(shop):
    with pytest.raises(backtest.NotEnoughData):
        backtest.run(weekly_series(days=60), "P", public.scenarios)
    with pytest.raises(backtest.NotEnoughData):
        services.train_store()
    call_command("train_forecast")
    assert "Not trained" in JobRun.objects.get(name="train_forecast").message


def test_gate_needs_every_check():
    series = weekly_series()
    cache = forecasters.Features(series)
    fold = backtest._fold(cache, 80, ["poisson"])
    perfect = np.nan_to_num(fold.actual)
    fold.forecasts = {"B1": perfect * 2, "poisson": perfect}
    test = {
        "B1": {"lead_time_wape": 0.5, "bias": 0.0},
        "poisson": {"lead_time_wape": 0.4, "bias": 0.1},
    }
    better = [{"model_better": True}]
    assert backtest._gate("P", test, [fold], "poisson", "B1", better)["passed"]
    store = backtest._gate("S", test, [fold], "poisson", "B1", better)
    assert not store["passed"] and not store["checks"]["bias_no_worse_by_more_than_2_points"]


# ------------------------------------------------------------------ model use
def _history(shop, length=40):
    milk = shop.product()
    with days_ago(length):
        shop.stocked(milk, 2000, expiry=300)
    for number in range(length - 1, 0, -1):
        with days_ago(number):
            shop.sell(milk, 3 + number % 4)
    return milk


def _saved(source, activate=True):
    series = from_store()
    booster = forecasters.train(forecasters.Features(series), series.days - 1, "poisson")
    result = {
        "chosen_objective": "poisson", "baseline": "B1", "fallback_groups": [], "volume_thresholds": [1.0, 2.0],
    }
    return services.save_run(series, result, booster, source, activate=activate)


def test_only_store_models_become_active(shop):
    milk = _history(shop)
    assert _saved(ModelRun.SYNTHETIC).status == ModelRun.CANDIDATE
    assert _saved(ModelRun.PUBLIC).status == ModelRun.CANDIDATE
    assert _saved(ModelRun.STORE, activate=False).status == ModelRun.REJECTED
    assert demand.for_products([milk.id])[milk.id].source == demand.MOVING_AVERAGE
    first = _saved(ModelRun.STORE)
    second = _saved(ModelRun.STORE)
    first.refresh_from_db()
    assert (first.status, second.status) == (ModelRun.RETIRED, ModelRun.ACTIVE)

    assert services.generate_forecasts() == forecasters.HORIZON
    assert services.generate_forecasts() == forecasters.HORIZON  # replaced, not doubled
    assert Forecast.objects.count() == forecasters.HORIZON
    assert demand.for_products([milk.id])[milk.id].source == demand.MODEL
    assert services.monitoring()["run"] == second

    with pytest.raises(PermissionDenied):
        services.retire(shop.stock, second.id)
    services.retire(shop.manager, second.id)
    with pytest.raises(ServiceError):
        services.retire(shop.manager, second.id)
    assert demand.for_products([milk.id])[milk.id].source == demand.MOVING_AVERAGE


def test_forecast_pages(shop, client):
    _history(shop)
    run = _saved(ModelRun.STORE)
    services.generate_forecasts()
    client.force_login(shop.manager)
    assert b"Active model against the moving average" in client.get("/forecasting/").content
    assert client.get(f"/forecasting/runs/{run.id}/").status_code == 200
    client.post(f"/forecasting/runs/{run.id}/")
    run.refresh_from_db()
    assert run.status == ModelRun.RETIRED


# ------------------------------------------------------------------ public data and commands
def test_public_file_mapping(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    rows = [
        {"store_id": 1, "product_id": 10, "dt": "2024-03-28", "sale_amount": 2.5, "stock_hour6_22_cnt": 0,
         "first_category_id": 3, "discount": 0.8},
        {"store_id": 1, "product_id": 10, "dt": "2024-03-29", "sale_amount": 0.0, "stock_hour6_22_cnt": 5,
         "first_category_id": 3, "discount": 1.0},
        {"store_id": 2, "product_id": 11, "dt": "2024-03-29", "sale_amount": 1.0, "stock_hour6_22_cnt": 0,
         "first_category_id": 4, "discount": 1.0},
    ]
    path = tmp_path / "sample.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path)
    series = public.load([path])
    assert series.keys == ["1-10", "2-11"] and series.days == 2
    assert series.units[0, 0] == 2.5 and np.isnan(series.units[0, 1]) and np.isnan(series.units[1, 0])
    assert series.discounted[0, 0] == 1 and series.excluded_stockout_days == 1
    assert public.load([path], sample=1).keys == public.load([path], sample=1).keys


def test_scheduled_commands(shop):
    milk = shop.product()
    shop.stocked(milk, 5, expiry=2)
    for name in ("check_expiry", "reconcile_stock", "build_daily_stats", "generate_forecasts"):
        call_command(name)
        assert JobRun.objects.get(name=name).outcome == "OK", name


def test_demo_data_is_marked_synthetic(db):
    from apps.accounts import roles
    from apps.inventory import queries
    from apps.sales.models import Sale
    from tests.conftest import make_user

    admin = make_user(roles.ADMIN, "demoadmin")
    demo.load(admin, 12)
    assert stats.data_source() == "SYNTHETIC" and Sale.objects.count() > 50
    assert queries.reconcile() == []
    with pytest.raises(ServiceError):
        demo.load(admin, 12)

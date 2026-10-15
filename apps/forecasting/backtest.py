"""Rolling-origin evaluation (docs/evaluation/AI_EVALUATION_PLAN.md sections 6 to 9).

The last 4 weeks are the test period and the 4 weeks before them are for validation.
Each weekly origin trains only on days up to that origin. The objective and the baseline
to beat are chosen on validation; the test period is used once, to report.
"""

from dataclasses import dataclass, replace

import numpy as np

from apps.forecasting import forecasters, metrics, simulation
from apps.forecasting.forecasters import HORIZON

FOLDS = 4
STEP = 7
# 4 validation and 4 test weeks, plus enough earlier days to train on.
MIN_DAYS = 85
# The middle assumed lead time (2 days) plus the daily review.
LEAD_DAYS = 3
REQUIRED_IMPROVEMENT = 0.05
BIAS_SLACK = 0.02
GROUPS = ["slow", "medium", "fast"]


class NotEnoughData(Exception):
    pass


@dataclass
class Fold:
    origin: int
    actual: np.ndarray   # (series, HORIZON), NaN where the day cannot be scored
    forecasts: dict      # name -> (series, HORIZON)
    booster: object = None


def origins(days):
    """(validation origins, test origins), oldest first."""
    last = days - 1 - HORIZON
    test = [last - STEP * k for k in range(FOLDS - 1, -1, -1)]
    validation = [test[0] - STEP * k for k in range(FOLDS, 0, -1)]
    return validation, test


def _fold(cache, origin, objectives):
    series = cache.series
    forecasts = forecasters.baselines(series, origin)
    actual = series.units[:, origin + 1: origin + 1 + HORIZON].copy()
    # Every model is scored on the same rows: those the baseline can forecast.
    actual[np.isnan(forecasts["B1"])] = np.nan
    booster = None
    for objective in objectives:
        booster = forecasters.train(cache, origin, objective)
        if booster is None:
            raise NotEnoughData("There are no sales to learn from before the first origin.")
        forecasts[objective] = forecasters.predict(booster, cache, origin)
    return Fold(origin, actual, forecasts, booster)


def _pooled(folds, name, rows=None):
    """(actual, forecast) windows of all folds, optionally for some series only."""
    pick = slice(None) if rows is None else rows
    return (
        np.vstack([f.actual[pick] for f in folds]),
        np.vstack([f.forecasts[name][pick] for f in folds]),
    )


def _flat(actual, forecast):
    usable = ~np.isnan(actual)
    return actual[usable], forecast[usable]


def _lead(folds, name, rows=None):
    return metrics.lead_time_wape(*_pooled(folds, name, rows), LEAD_DAYS)


def _report_for(folds, name, rows=None):
    result = metrics.score(*_flat(*_pooled(folds, name, rows)))
    result["lead_time_wape"] = _lead(folds, name, rows)
    return result


def volume_thresholds(series, until):
    """Average daily sales that separate slow, medium and fast products."""
    totals = np.nansum(series.units[:, :until], axis=1)
    counts = (~np.isnan(series.units[:, :until])).sum(axis=1)
    means = np.divide(totals, counts, out=np.zeros(len(counts)), where=counts > 0)
    low, high = np.quantile(means, [1 / 3, 2 / 3])
    return means, [float(low), float(high)]


def group_of(means, thresholds):
    return np.searchsorted(np.array(thresholds), means, side="left")


def _gate(track, test, folds, model, baseline, simulations):
    """The checks of section 9. Public data never activates anything."""
    gain = metrics.improvement(test[model]["lead_time_wape"], test[baseline]["lead_time_wape"])
    wins = 0
    for fold in folds:
        ours, theirs = _lead([fold], model), _lead([fold], baseline)
        wins += ours is not None and theirs is not None and ours < theirs
    checks = {
        "lead_time_wape_at_least_5_percent_lower": gain is not None and gain >= REQUIRED_IMPROVEMENT,
        "better_in_most_weekly_folds": wins > len(folds) / 2,
    }
    if track == "S":
        ours, theirs = test[model]["bias"], test[baseline]["bias"]
        checks["bias_no_worse_by_more_than_2_points"] = (
            ours is not None and theirs is not None and abs(ours) <= abs(theirs) + BIAS_SLACK
        )
        checks["simulation_rule"] = bool(simulations) and simulations[0]["model_better"]
    return {
        "track": track, "relative_improvement": gain, "folds_won": int(wins), "folds": len(folds),
        "checks": {name: bool(value) for name, value in checks.items()},
        "passed": all(checks.values()),
    }


def run(series, track, scenarios):
    """`track` is "P" (public) or "S" (store). `scenarios(series, test_start)` returns
    [(label, simulation.Inputs, {setting: (value, source)})], the base case first."""
    if series.days < MIN_DAYS:
        raise NotEnoughData(f"{series.days} days of data; at least {MIN_DAYS} are needed.")
    validation_origins, test_origins = origins(series.days)
    cache = forecasters.Features(series)

    validation = [_fold(cache, t, forecasters.OBJECTIVES) for t in validation_origins]
    if all(np.isnan(f.actual).all() for f in validation):
        raise NotEnoughData("No usable days in the validation period.")
    on_validation = {
        name: _report_for(validation, name) for name in ["B1", "B2", *forecasters.OBJECTIVES]
    }

    def by_error(name):
        value = on_validation[name]["lead_time_wape"]
        return np.inf if value is None else value

    objective = min(forecasters.OBJECTIVES, key=by_error)
    baseline = min(["B1", "B2"], key=by_error)

    test = [_fold(cache, t, [objective]) for t in test_origins]
    if all(np.isnan(f.actual).all() for f in test):
        raise NotEnoughData("No usable days in the test period.")
    names = ["B1", "B2", objective]
    on_test = {name: _report_for(test, name) for name in names}

    means, thresholds = volume_thresholds(series, validation_origins[0] + 1)
    groups = group_of(means, thresholds)
    breakdown = {"horizon": {}, "volume": {}, "category": {}}
    for h in range(HORIZON):
        breakdown["horizon"][str(h + 1)] = {
            name: metrics.score(*_flat(*(block[:, h] for block in _pooled(test, name))))["wape"]
            for name in names
        }
    fallback = []
    for number, label in enumerate(GROUPS):
        rows = groups == number
        if not rows.any():
            continue
        breakdown["volume"][label] = {name: _lead(test, name, rows) for name in names}
        ours, theirs = _lead(validation, objective, rows), _lead(validation, baseline, rows)
        if ours is not None and theirs is not None and ours > theirs:
            fallback.append(label)
    for category in sorted(set(series.category.tolist())):
        rows = series.category == category
        breakdown["category"][str(category)] = {name: _lead(test, name, rows) for name in names}
    wins = losses = 0
    for i in range(len(series.keys)):
        ours = metrics.score(*_flat(*_pooled(test, objective, [i])))["mae"]
        theirs = metrics.score(*_flat(*_pooled(test, baseline, [i])))["mae"]
        if ours is not None:
            wins += ours < theirs
            losses += ours > theirs
    breakdown["products"] = {"model_better": int(wins), "model_worse": int(losses)}

    simulations = _simulate(cache, test, objective, baseline, scenarios)
    scored = sum(int((~np.isnan(f.actual)).sum()) for f in test)
    return {
        "track": track,
        "data": {
            "series": len(series.keys), "days": series.days, "from": str(series.dates[0]),
            "to": str(series.dates[-1]), "stockout_days_excluded": series.excluded_stockout_days,
            "test_rows_scored": scored,
            "test_rows_excluded": len(series.keys) * HORIZON * FOLDS - scored,
        },
        "settings": {
            "horizon": HORIZON, "lead_time_days_for_wape": LEAD_DAYS, "folds": FOLDS,
            "validation_origins": [str(series.dates[t]) for t in validation_origins],
            "test_origins": [str(series.dates[t]) for t in test_origins],
            "lightgbm": {**forecasters.PARAMETERS, "rounds": forecasters.ROUNDS},
            "objectives_tried": forecasters.OBJECTIVES, "features": forecasters.FEATURES,
        },
        "chosen_objective": objective,
        "baseline": baseline,
        "validation": on_validation,
        "test": on_test,
        "breakdown": breakdown,
        "fallback_groups": fallback,
        "volume_thresholds": thresholds,
        "simulation": simulations,
        "gate": _gate(track, on_test, test, objective, baseline, simulations),
    }


def _simulate(cache, test, objective, baseline, scenarios):
    series = cache.series
    start = test[0].origin + 1
    demand = series.units[:, start:]
    forecasts = {baseline: [], objective: []}
    for day in range(start, series.days):
        # The model in use on a day is the one trained at the latest origin before it.
        booster = [f for f in test if f.origin <= day][-1].booster
        forecasts[objective].append(forecasters.predict(booster, cache, day))
        forecasts[baseline].append(forecasters.baselines(series, day)[baseline])
    results = []
    for label, inputs, assumptions in scenarios(series, start):
        ours = simulation.simulate(demand, forecasts[objective], inputs)
        theirs = simulation.simulate(demand, forecasts[baseline], inputs)
        results.append({
            "scenario": label, "assumptions": assumptions, "model": ours, "baseline": theirs,
            "model_better": bool(simulation.model_is_better(ours, theirs)),
        })
    return results


def censoring_check(series, seed=forecasters.SEED):
    """Section 4: should stockout days be left out, or filled with an estimate?

    High-selling days that were really observed are hidden, as a sell-out would hide
    them, and both treatments are scored against the truth on the validation weeks.
    """
    validation_origins, _ = origins(series.days)
    boundary = validation_origins[0] + 1
    generator = np.random.default_rng(seed)
    history = series.units[:, :boundary]
    hidden = np.zeros(history.shape, dtype=bool)
    for i, row in enumerate(history):
        if (~np.isnan(row)).sum() >= forecasters.MIN_VALID_DAYS:
            high = row >= np.nanquantile(row, 0.8)
            hidden[i] = high & (generator.random(len(row)) < 0.5)

    excluded = series.units.copy()
    excluded[:, :boundary][hidden] = np.nan
    filled = excluded.copy()
    for i, d in zip(*np.nonzero(hidden)):
        earlier = filled[i, np.arange(d - 7, -1, -7)]
        earlier = earlier[~np.isnan(earlier)][:4]
        if len(earlier):
            filled[i, d] = earlier.mean()

    results = {}
    for name, units in (("excluded", excluded), ("filled", filled)):
        cache = forecasters.Features(replace(series, units=units))
        folds = []
        for t in validation_origins:
            fold = _fold(cache, t, ["poisson"])
            # Score against what really happened.
            truth = series.units[:, t + 1: t + 1 + HORIZON].copy()
            truth[np.isnan(fold.forecasts["B1"])] = np.nan
            fold.actual = truth
            folds.append(fold)
        results[name] = {key: _lead(folds, key) for key in ("B1", "poisson")}
    gain = metrics.improvement(results["filled"]["poisson"], results["excluded"]["poisson"])
    return {
        "hidden_days": int(hidden.sum()), "lead_time_wape": results,
        "filled_clearly_better": bool(gain is not None and gain >= REQUIRED_IMPROVEMENT),
    }

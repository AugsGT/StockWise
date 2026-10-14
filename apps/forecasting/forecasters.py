"""The two baselines and the LightGBM model.

Everything here is given an origin day `t` and reads only columns up to and including `t`.
"""

from datetime import timedelta

import numpy as np

HORIZON = 7
MIN_VALID_DAYS = 14     # a baseline needs this many usable days
FIRST_ORIGIN = 13       # earliest day used to build training rows
SEED = 42
OBJECTIVES = ["poisson", "tweedie"]
PARAMETERS = {
    "learning_rate": 0.05, "num_leaves": 31, "min_data_in_leaf": 20, "seed": SEED,
    "deterministic": True, "force_col_wise": True, "num_threads": 1, "verbosity": -1,
}
ROUNDS = 200

FEATURES = [
    "latest", "lag7", "lag14", "lag28", "mean7", "std7", "valid7", "mean28", "std28", "valid28",
    "weekday", "week", "month", "price", "discounted28", "product", "category", "horizon",
]
CATEGORICAL = ["weekday", "product", "category"]


def moving_average(series, t):
    """B1: mean of the last 28 usable days. NaN with fewer than 14."""
    result = np.full(len(series.keys), np.nan)
    for i, row in enumerate(series.units[:, : t + 1]):
        recent = row[~np.isnan(row)][-28:]
        if len(recent) >= MIN_VALID_DAYS:
            result[i] = recent.mean()
    return result


def same_weekday(series, t, h, fallback):
    """B2: mean of the same weekday over the last 4 usable weeks."""
    result = fallback.copy()
    latest = t + h - 7 * ((h + 6) // 7)  # the last same weekday that is not after t
    columns = series.units[:, np.arange(latest, -1, -7)] if latest >= 0 else None
    if columns is not None:
        for i, row in enumerate(columns):
            recent = row[~np.isnan(row)][:4]
            if len(recent) and not np.isnan(fallback[i]):
                result[i] = recent.mean()
    return result


def _window(values, t, size):
    """Mean, spread and number of usable values in the `size` days ending at t."""
    block = values[:, max(0, t - size + 1): t + 1]
    count = (~np.isnan(block)).sum(axis=1)
    total = np.nansum(block, axis=1)
    mean = np.divide(total, count, out=np.full(len(block), np.nan), where=count > 0)
    squares = np.nansum((block - mean[:, None]) ** 2, axis=1)
    spread = np.sqrt(np.divide(squares, count, out=np.full(len(block), np.nan), where=count > 0))
    return mean, spread, count


def _last_value(values, t):
    result = np.full(len(values), np.nan)
    for i, row in enumerate(values[:, : t + 1]):
        known = row[~np.isnan(row)]
        if len(known):
            result[i] = known[-1]
    return result


def features(series, t, h):
    """One row per series for forecasting day t+h from day t."""
    n = len(series.keys)
    missing = np.full(n, np.nan)

    def day(back):
        return series.units[:, t - back] if t - back >= 0 else missing

    target = series.dates[t] + timedelta(days=h)
    # A season can only be learnt once it has been seen.
    seasonal = t >= 365
    recent_discount = series.discounted[:, max(0, t - 27): t + 1].mean(axis=1)
    columns = [
        day(0), day(6), day(13), day(27),
        *_window(series.units, t, 7), *_window(series.units, t, 28),
        np.full(n, target.weekday()),
        np.full(n, target.isocalendar().week) if seasonal else missing,
        np.full(n, target.month) if seasonal else missing,
        _last_value(series.price, t), recent_discount,
        series.codes, series.category, np.full(n, h),
    ]
    return np.column_stack(columns).astype(float)


class Features:
    """Feature rows are reused across folds, so build each (t, h) once."""

    def __init__(self, series):
        self.series = series
        self.cache = {}

    def get(self, t, h):
        if (t, h) not in self.cache:
            self.cache[(t, h)] = features(self.series, t, h)
        return self.cache[(t, h)]


def train(cache, origin, objective):
    """Trains on every row whose target day is on or before `origin`."""
    import lightgbm as lgb

    series = cache.series
    rows, targets = [], []
    for t in range(FIRST_ORIGIN, origin):
        for h in range(1, HORIZON + 1):
            if t + h > origin:
                break
            actual = series.units[:, t + h]
            usable = ~np.isnan(actual)
            if usable.any():
                rows.append(cache.get(t, h)[usable])
                targets.append(actual[usable])
    if not rows:
        return None
    data = lgb.Dataset(
        np.vstack(rows), label=np.concatenate(targets), feature_name=FEATURES,
        categorical_feature=CATEGORICAL, free_raw_data=True,
    )
    parameters = {**PARAMETERS, "objective": objective}
    if np.concatenate(targets).sum() == 0:
        return None  # nothing was ever sold: there is nothing to learn
    return lgb.train(parameters, data, num_boost_round=ROUNDS)


def predict(booster, cache, t):
    """(series, HORIZON) forecasts made at the end of day t."""
    columns = [np.maximum(booster.predict(cache.get(t, h)), 0) for h in range(1, HORIZON + 1)]
    return np.column_stack(columns)


def baselines(series, t):
    """{name: (series, HORIZON)} for both baselines."""
    first = moving_average(series, t)
    return {
        "B1": np.column_stack([first] * HORIZON),
        "B2": np.column_stack([same_weekday(series, t, h, first) for h in range(1, HORIZON + 1)]),
    }

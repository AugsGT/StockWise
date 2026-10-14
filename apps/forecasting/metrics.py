"""Forecast error measures. Inputs are flat arrays over usable days only."""

import numpy as np


def score(actual, forecast):
    if len(actual) == 0:
        return {"rows": 0, "mae": None, "rmse": None, "wape": None, "bias": None}
    error = forecast - actual
    total = float(actual.sum())
    return {
        "rows": int(len(actual)),
        "mae": float(np.abs(error).mean()),
        "rmse": float(np.sqrt((error ** 2).mean())),
        # Not defined when nothing was sold.
        "wape": float(np.abs(error).sum()) / total if total else None,
        "bias": float(error.sum()) / total if total else None,
    }


def lead_time_wape(actual, forecast, lead_days):
    """WAPE of demand summed over the lead time.

    `actual` and `forecast` are (windows, horizon). Unusable days are left out of both
    sums, so the two always cover the same days.
    """
    actual, forecast = actual[:, :lead_days], forecast[:, :lead_days]
    usable = ~np.isnan(actual) & ~np.isnan(forecast)
    windows = usable.any(axis=1)
    sold = np.where(usable, actual, 0).sum(axis=1)[windows]
    expected = np.where(usable, forecast, 0).sum(axis=1)[windows]
    total = float(sold.sum())
    return float(np.abs(expected - sold).sum()) / total if total else None


def improvement(model, baseline):
    """Relative improvement: 0.05 means the model's error is 5% lower."""
    if model is None or not baseline:
        return None
    return (baseline - model) / baseline

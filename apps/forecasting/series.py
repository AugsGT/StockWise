"""Daily sales as arrays: one row per product, one column per day.

`units` is NaN wherever a day cannot be used as an observation of demand: the product
was out of stock, not on sale, or there is no data. Models and metrics skip NaN.
"""

from dataclasses import dataclass
from datetime import timedelta

import numpy as np

from apps.catalog.models import Product
from apps.core import clock
from apps.forecasting import stats


@dataclass
class Series:
    keys: list              # product id, or "store-product" for public data
    dates: list             # consecutive days
    units: np.ndarray       # (series, days) units sold; NaN when the day is not usable
    price: np.ndarray       # (series, days) average selling price; NaN without sales
    discounted: np.ndarray  # (series, days) share of units sold at a discount
    category: np.ndarray    # (series,) integer category
    codes: np.ndarray       # (series,) stable integer identifying the product
    excluded_stockout_days: int = 0

    @property
    def days(self):
        return len(self.dates)


def empty(keys, dates, category, codes=None):
    shape = (len(keys), len(dates))
    return Series(
        keys=list(keys), dates=list(dates), units=np.full(shape, np.nan), price=np.full(shape, np.nan),
        discounted=np.zeros(shape), category=np.array(category, dtype=int),
        codes=np.arange(len(keys)) if codes is None else np.array(codes, dtype=int),
    )


def from_store(end=None, product_ids=None):
    """The store's own history up to `end` (default yesterday: today is not complete)."""
    end = end or clock.today() - timedelta(days=1)
    rows = stats.compute(product_ids, end=end)
    if not rows:
        return None
    start = min(row.date for row in rows)
    dates = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    keys = sorted({row.product_id for row in rows})
    categories = dict(Product.objects.filter(id__in=keys).values_list("id", "category_id"))
    series = empty(keys, dates, [categories[key] for key in keys], codes=keys)
    index = {key: i for i, key in enumerate(keys)}
    for row in rows:
        i, d = index[row.product_id], (row.date - start).days
        if row.was_out_of_stock:
            series.excluded_stockout_days += 1
        else:
            series.units[i, d] = float(row.units_sold)
        if row.units_sold:
            series.price[i, d] = float(row.avg_price)
            series.discounted[i, d] = float(row.discounted_units / row.units_sold)
    return series

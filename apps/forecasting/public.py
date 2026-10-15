"""Reads the FreshRetailNet-50K parquet files (track P, offline only).

https://huggingface.co/datasets/Dingdong-Inc/FreshRetailNet-50K, CC BY 4.0.
Nothing here downloads anything: give it a file you have already obtained.

Mapping to the store system:
* a series is one (store_id, product_id) pair;
* `sale_amount` is used as the quantity sold, in the dataset's own unit;
* `stock_hour6_22_cnt` counts out-of-stock hours between 06:00 and 22:00, so a day with
  any such hour is treated as censored and left out;
* `discount` below 1 marks the day's sales as discounted; there is no price column;
* weather, holiday and activity columns are ignored, as the store records none.
"""

import hashlib
from datetime import date, timedelta

import numpy as np

from apps.forecasting import simulation
from apps.forecasting.series import empty

COLUMNS = [
    "store_id", "product_id", "dt", "sale_amount", "stock_hour6_22_cnt", "first_category_id", "discount",
]


def _order(key):
    return hashlib.sha256(f"{key[0]}-{key[1]}".encode()).hexdigest()


def load(paths, sample=500):
    """A fixed sample: the series whose keys hash lowest, so every run picks the same ones."""
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    table = pa.concat_tables([pq.read_table(path, columns=COLUMNS) for path in paths])
    keys = table.group_by(["store_id", "product_id"]).aggregate([])
    pairs = sorted(zip(keys["store_id"].to_pylist(), keys["product_id"].to_pylist()), key=_order)[:sample]
    chosen = set(pairs)
    stores = pa.array(sorted({store for store, _ in chosen}))
    table = table.filter(pc.is_in(table["store_id"], value_set=stores))
    rows = [row for row in table.to_pylist() if (row["store_id"], row["product_id"]) in chosen]

    for row in rows:
        row["dt"] = date.fromisoformat(str(row["dt"])[:10])
    first = min(row["dt"] for row in rows)
    last = max(row["dt"] for row in rows)
    dates = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    ordered = sorted(chosen)
    index = {pair: i for i, pair in enumerate(ordered)}
    category = {(row["store_id"], row["product_id"]): int(row["first_category_id"]) for row in rows}
    series = empty([f"{s}-{p}" for s, p in ordered], dates, [category[pair] for pair in ordered])
    for row in rows:
        i = index[(row["store_id"], row["product_id"])]
        d = (row["dt"] - first).days
        if row["stock_hour6_22_cnt"] > 0:
            series.excluded_stockout_days += 1
            continue
        series.units[i, d] = float(row["sale_amount"])
        if row["sale_amount"] and row["discount"] is not None:
            series.discounted[i, d] = 1.0 if row["discount"] < 1 else 0.0
    return series


# Section 8.1: values chosen for comparison, not measured. (low, middle, high)
ASSUMED = {
    "lead_days": (1, 2, 4),
    "shelf_life_days": (2, 5, 10),
    "start_stock_days": (0, 3, 7),
    "safety_stock_days": (0, 1, 3),
}


def scenarios(series, test_start):
    """The middle case, then each setting changed on its own."""
    before = series.units[:, :test_start]
    counts = (~np.isnan(before)).sum(axis=1)
    daily = np.divide(np.nansum(before, axis=1), counts, out=np.zeros(len(counts)), where=counts > 0)
    n = len(series.keys)
    middle = {name: values[1] for name, values in ASSUMED.items()}
    cases = [("middle", middle)]
    for name, (low, _, high) in ASSUMED.items():
        cases.append((f"{name}={low}", {**middle, name: low}))
        cases.append((f"{name}={high}", {**middle, name: high}))
    result = []
    for label, values in cases:
        inputs = simulation.Inputs(
            lead=np.full(n, values["lead_days"]),
            shelf_life=np.full(n, values["shelf_life_days"]),
            start_stock=daily * values["start_stock_days"],
            safety=daily * values["safety_stock_days"],
            min_order=np.zeros(n),
            multiple=np.full(n, 0.001),
        )
        result.append((label, inputs, {name: [value, "assumed"] for name, value in values.items()}))
    return result

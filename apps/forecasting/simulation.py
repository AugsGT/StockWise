"""Replays demand day by day to compare replenishment under two forecasts.

Each day: receive due orders, discard expired stock, sell oldest-expiry first, then order
with the same formula the application uses. Only the forecast differs between runs.
Days without usable demand (stockout in the data) have no demand here, so simulated
stockouts may be understated.
"""

from dataclasses import dataclass
from decimal import Decimal

import numpy as np

from apps.procurement.calculations import replenishment

REVIEW_DAYS = 1
SMALL = 1e-9


@dataclass
class Inputs:
    """One value per series."""

    lead: np.ndarray         # whole days from ordering to arrival, at least 1
    shelf_life: np.ndarray   # usable days of newly arrived stock
    start_stock: np.ndarray  # units on hand on the first day
    safety: np.ndarray       # safety stock in units
    min_order: np.ndarray
    multiple: np.ndarray     # pack size; a tiny value means any quantity
    cost: np.ndarray | None = None  # unit cost, when known


def _decimal(value):
    return Decimal(str(round(float(value), 3)))


def simulate(demand, forecasts, inputs):
    """`demand` is (series, days). `forecasts[d]` is (series, horizon): the expected demand
    of the days after day d, made at the end of day d."""
    series_count, day_count = demand.shape
    served = wanted = expired = held = expired_value = held_value = 0.0
    stockout_days = orders = 0
    for i in range(series_count):
        lead = int(inputs.lead[i])
        shelf = int(inputs.shelf_life[i])
        cost = float(inputs.cost[i]) if inputs.cost is not None else 0.0
        batches = []  # [last usable day, quantity], oldest first
        if inputs.start_stock[i] > 0:
            batches.append([shelf - 1, float(inputs.start_stock[i])])
        due = {}
        for day in range(day_count):
            if day in due:
                batches.append([day + shelf - 1, due.pop(day)])
            old = sum(q for last, q in batches if last < day)
            expired += old
            expired_value += old * cost
            batches = sorted(b for b in batches if b[0] >= day and b[1] > SMALL)

            need = 0.0 if np.isnan(demand[i, day]) else float(demand[i, day])
            wanted += need
            for batch in batches:
                take = min(batch[1], need)
                batch[1] -= take
                need -= take
                served += take
            if need > SMALL:
                stockout_days += 1

            on_hand = sum(q for _, q in batches)
            held += on_hand
            held_value += on_hand * cost

            # Review at the end of the day: cover the lead time and the next review.
            expected = forecasts[day][i]
            days_to_cover = lead + REVIEW_DAYS
            known = np.nan_to_num(expected[:days_to_cover])
            total = known.sum() + np.nan_to_num(expected).mean() * max(0, days_to_cover - len(known))
            # Stock that expires tonight cannot meet future demand.
            usable = sum(q for last, q in batches if last > day)
            _, quantity = replenishment(
                _decimal(total), _decimal(inputs.safety[i]), _decimal(usable),
                _decimal(sum(due.values())), _decimal(inputs.min_order[i]), _decimal(inputs.multiple[i]),
            )
            if quantity > 0:
                due[day + lead] = due.get(day + lead, 0.0) + float(quantity)
                orders += 1
    product_days = series_count * day_count
    result = {
        "fill_rate": served / wanted if wanted else None,
        "stockout_days": stockout_days,
        "average_inventory": held / product_days if product_days else None,
        "expired_units": expired,
        "orders": orders,
    }
    if inputs.cost is not None:
        result["expired_value"] = expired_value
        result["average_inventory_value"] = held_value / day_count if day_count else None
    return result


def model_is_better(model, baseline):
    """The rule of docs/evaluation/AI_EVALUATION_PLAN.md section 9.2, point 4."""
    slack = 1.02
    fewer_stockouts = (
        model["stockout_days"] < baseline["stockout_days"]
        and model["expired_units"] <= baseline["expired_units"] * slack
        and model["average_inventory"] <= baseline["average_inventory"] * slack
    )
    less_waste = (
        model["expired_units"] < baseline["expired_units"]
        and model["stockout_days"] <= baseline["stockout_days"] * slack
    )
    return fewer_stockouts or less_waste

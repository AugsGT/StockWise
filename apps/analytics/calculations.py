"""Metric definitions and pure formulas. Nothing here reads the database.

The definitions are the contract in docs/history/BUSINESS_ANALYTICS_IMPLEMENTATION_PLAN.md 4.3.
The text is shown to users beside the figures.
"""

import math
from decimal import ROUND_HALF_UP, Decimal
from statistics import median

from apps.analytics import periods
from apps.core.values import money

ZERO = Decimal("0")
HUNDRED = Decimal("100")
TREND_WEEKS = 8
UNUSUAL_MIN_UNITS = 5

DEFINITIONS = {
    "sales_value": "Total of completed sale lines, including tax, on the day sold.",
    "refunds": "Refunds including tax, on the day of the return.",
    "net_sales": "Sales value minus refunds, including tax.",
    "net_revenue": "Sales minus refunds, both excluding tax.",
    "cogs": "Batch cost of the units sold, minus the cost of units returned in the period. "
            "Rounded to cents for each batch sold.",
    "gross_profit": "Net revenue minus cost of goods sold. It is not net profit: expenses are not recorded.",
    "margin_pct": "Gross profit as a percentage of net revenue. Not defined when net revenue is zero or less.",
    "discounts": "Discounts as entered at the till.",
    "transactions": "Completed sales. For a product or category: sales containing it, so rows do not add up.",
    "avg_transaction_value": "Sales value divided by completed sales, before refunds.",
    "units": "Units sold. Returns are shown separately and not subtracted.",
    "returned_units": "Units returned in the period.",
    "share_pct": "This row's net revenue as a percentage of the total for the period.",
    "profit_share_pct": "This row's gross profit as a percentage of the total for the period.",
    "stock_value": "Quantity on hand times batch cost, rounded to cents for each batch.",
    "sellable_value": "Stock value of batches that are not expired or on hold.",
    "held_value": "Stock value of quarantined batches that have not expired.",
    "expired_value": "Stock value of expired batches.",
    "unexpired_value": "Stock value of batches that had not expired. Past quarantine is not reconstructed.",
    "turns": "Cost of goods sold in the period divided by the average daily closing stock value in the "
             "period. Not annualised.",
    "days_of_cover": "Sellable quantity now divided by units per in-stock day over the last 28 days. "
                     "Not defined when nothing sold.",
    "days_since_sale": "Days since the product was last in a completed sale.",
    "stockout_days": "Days in the period on which the product had no sellable stock at some point.",
    "loss_value": "Wastage and expiry loss at batch cost, including disposed returns.",
    "adjustment_value": "Stock adjustments and stocktake differences at batch cost. Negative is a shortfall.",
    "purchase_value": "Goods received times receipt cost, from posted deliveries. Opening stock is not a "
                      "purchase. This is not money paid.",
    "avg_unit_cost": "Purchase value divided by quantity received.",
    "outstanding_value": "Quantity still to arrive times order cost, on approved, submitted, confirmed "
                         "and partly received orders.",
    "sales_together": "Completed sales containing both products.",
    "lift": "How much more often the two sell together than if they were unrelated. 1 means no link.",
}


def share(part, total):
    """`part` as a percentage of `total`, or None when the total is zero or less."""
    if part is None or total is None or total <= 0:
        return None
    return (part / total * HUNDRED).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def ratio(top, bottom, places="0.01"):
    if top is None or not bottom or bottom <= 0:
        return None
    return (top / bottom).quantize(Decimal(places), rounding=ROUND_HALF_UP)


def tax_share(line_tax, line_total, refunded):
    """The tax inside the amount refunded so far on one sale line."""
    return money(line_tax * refunded / line_total) if line_total else money(ZERO)


def change(current, previous, current_coverage=periods.COMPLETE, previous_coverage=periods.COMPLETE,
           is_percentage=False):
    """The difference between two periods. A percentage is given only when it means something."""
    result = {"value": current, "previous": previous, "change": None, "change_pct": None, "change_note": None}
    if previous_coverage == periods.NOT_RECORDED:
        result.update(previous=None, change_note="the earlier period is not recorded")
        return result
    if current_coverage == periods.NOT_RECORDED:
        result.update(value=None, change_note="this period is not recorded")
        return result
    if current is None or previous is None:
        result["change_note"] = "not defined for one of the periods"
        return result
    result["change"] = current - previous
    if is_percentage:
        result["change_note"] = "the change is in percentage points"
    elif periods.PARTIAL in (current_coverage, previous_coverage):
        result["change_note"] = "one period is only partly recorded"
    elif previous == 0:
        result["change_note"] = "the earlier value is zero"
    elif previous < 0:
        result["change_note"] = "the earlier value is negative"
    else:
        result["change_pct"] = (Decimal(result["change"]) / previous * HUNDRED).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    return result


def mann_kendall(values):
    """Returns (direction score S, two-sided p value) for a series in time order.

    The normal approximation with a correction for ties, usable from about 8 values.
    """
    count = len(values)
    score = sum(
        (later > earlier) - (later < earlier)
        for i, earlier in enumerate(values) for later in values[i + 1:]
    )
    ties = {}
    for value in values:
        ties[value] = ties.get(value, 0) + 1
    variance = count * (count - 1) * (2 * count + 5)
    variance -= sum(t * (t - 1) * (2 * t + 5) for t in ties.values())
    variance /= 18
    if score == 0 or variance <= 0:
        return score, 1.0
    z = (abs(score) - 1) / math.sqrt(variance)
    return score, math.erfc(z / math.sqrt(2))


def trend(weekly_values):
    """Whether complete weeks, oldest first, show a consistent trend."""
    weeks = len(weekly_values)
    if weeks < TREND_WEEKS:
        return {"weeks": weeks, "verdict": "not_enough_history", "p_value": None}
    score, p_value = mann_kendall(weekly_values)
    verdict = "no_consistent_trend"
    if p_value < 0.05:
        verdict = "consistent_rise" if score > 0 else "consistent_fall"
    return {"weeks": weeks, "verdict": verdict, "p_value": round(p_value, 4)}


def unusual(latest, earlier_weeks):
    """Compares the latest week with eight earlier weekly totals of the same product."""
    if len(earlier_weeks) < TREND_WEEKS:
        return None
    if abs(latest - median(earlier_weeks)) < UNUSUAL_MIN_UNITS:
        return "usual"
    if latest > max(earlier_weeks):
        return "unusually_high"
    if latest < min(earlier_weeks):
        return "unusually_low"
    return "usual"


def text(value, unit):
    """A figure as the decimal text used in results."""
    if value is None or unit in ("count", "text", "date"):
        return value
    places = {"money": "0.01", "quantity": "0.001", "percent": "0.01", "ratio": "0.01",
              "cost": "0.0001", "days": "0.1"}[unit]
    return f"{Decimal(value).quantize(Decimal(places), rounding=ROUND_HALF_UP):f}"


def ranked(rows, field, descending):
    """Rows ordered by one figure. Rows without that figure go last either way."""
    with_figure = [row for row in rows if row.get(field) is not None]
    without = [row for row in rows if row.get(field) is None]
    with_figure.sort(key=lambda row: row[field], reverse=descending)
    return with_figure + without

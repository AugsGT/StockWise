"""Period names, comparisons and the pure formulas. Expected values are worked by hand."""

from datetime import date
from decimal import Decimal as D

import pytest

from apps.analytics import calculations as calc
from apps.analytics import periods
from apps.core.errors import ServiceError
from tests.analytics_helpers import TODAY, on


def span(period):
    return period.start, period.end


@pytest.mark.parametrize("name, start, end, finished", [
    ("today", date(2026, 3, 18), date(2026, 3, 18), False),
    ("yesterday", date(2026, 3, 17), date(2026, 3, 17), True),
    ("this_week", date(2026, 3, 16), date(2026, 3, 18), False),
    ("last_week", date(2026, 3, 9), date(2026, 3, 15), True),
    ("this_month", date(2026, 3, 1), date(2026, 3, 18), False),
    ("last_month", date(2026, 2, 1), date(2026, 2, 28), True),
    ("this_quarter", date(2026, 1, 1), date(2026, 3, 18), False),
    ("last_quarter", date(2025, 10, 1), date(2025, 12, 31), True),
    ("last_7_days", date(2026, 3, 12), date(2026, 3, 18), False),
    ("last_30_days", date(2026, 2, 17), date(2026, 3, 18), False),
])
def test_named_periods(name, start, end, finished):
    with on(TODAY):
        period = periods.resolve(name)
    assert (period.start, period.end, period.finished) == (start, end, finished)


@pytest.mark.parametrize("name, start, end", [
    ("today", date(2026, 3, 17), date(2026, 3, 17)),
    ("yesterday", date(2026, 3, 16), date(2026, 3, 16)),
    ("this_week", date(2026, 3, 9), date(2026, 3, 11)),
    ("last_week", date(2026, 3, 2), date(2026, 3, 8)),
    ("this_month", date(2026, 2, 1), date(2026, 2, 18)),
    ("last_month", date(2026, 1, 1), date(2026, 1, 31)),
    ("this_quarter", date(2025, 10, 1), date(2025, 12, 16)),  # 77 days into each quarter
    ("last_quarter", date(2025, 7, 1), date(2025, 9, 30)),
    ("last_7_days", date(2026, 3, 5), date(2026, 3, 11)),
    ("last_30_days", date(2026, 1, 18), date(2026, 2, 16)),
])
def test_previous_period(name, start, end):
    with on(TODAY):
        earlier, _ = periods.comparison(periods.resolve(name), "previous_period")
    assert span(earlier) == (start, end)


def test_a_longer_month_is_compared_with_the_whole_shorter_one():
    with on(date(2026, 3, 31)):
        period = periods.resolve("this_month")
        earlier, _ = periods.comparison(period, "previous_period")
    assert (period.days, earlier.days) == (31, 28)
    assert span(earlier) == (date(2026, 2, 1), date(2026, 2, 28))


def test_first_day_of_a_month_and_quarter():
    with on(date(2026, 4, 1)):
        month = periods.resolve("this_month")
        earlier, _ = periods.comparison(month, "previous_period")
        quarter = periods.resolve("last_quarter")
    assert span(month) == (date(2026, 4, 1), date(2026, 4, 1))
    assert span(earlier) == (date(2026, 3, 1), date(2026, 3, 1))
    assert span(quarter) == (date(2026, 1, 1), date(2026, 3, 31))


def test_leap_day_one_year_earlier():
    with on(date(2028, 2, 29)):
        earlier, _ = periods.comparison(periods.resolve("today"), "previous_year")
    assert span(earlier) == (date(2027, 2, 28), date(2027, 2, 28))


@pytest.mark.parametrize("arguments", [
    {"name": "last_year"},
    {"name": "custom"},
    {"name": "custom", "from_date": date(2026, 3, 2), "to_date": date(2026, 3, 1)},
    {"name": "custom", "from_date": date(2026, 3, 1), "to_date": date(2026, 3, 19)},
    {"name": "custom", "from_date": date(2023, 3, 17), "to_date": date(2026, 3, 18)},
    {"name": "today", "from_date": date(2026, 3, 1)},
])
def test_periods_that_are_refused(arguments):
    with on(TODAY), pytest.raises(ServiceError):
        periods.resolve(**arguments)


def test_the_longest_period_is_1096_days():
    with on(TODAY):
        period = periods.resolve("custom", date(2023, 3, 19), TODAY)
    assert period.days == 1096


def test_comparison_dates_are_only_for_the_custom_comparison():
    with on(TODAY):
        today = periods.resolve("today")
        with pytest.raises(ServiceError):
            periods.comparison(today, "previous_period", date(2026, 1, 1))
        with pytest.raises(ServiceError):
            periods.comparison(today, "custom", date(2026, 1, 1))
        assert periods.comparison(today, "none") == (None, "")


def test_coverage():
    with on(TODAY):
        month = periods.resolve("this_month")
    assert periods.coverage(month, None) == periods.NOT_RECORDED
    assert periods.coverage(month, date(2026, 3, 19)) == periods.NOT_RECORDED
    assert periods.coverage(month, date(2026, 3, 2)) == periods.PARTIAL
    assert periods.coverage(month, date(2026, 3, 1)) == periods.COMPLETE


# ---------------------------------------------------------------- formulas
def test_percentage_change():
    result = calc.change(D("150"), D("120"))
    assert (result["change"], result["change_pct"], result["change_note"]) == (D("30"), D("25.00"), None)


def test_percentage_change_with_whole_numbers():
    assert calc.change(3, 2)["change_pct"] == D("50.00")


@pytest.mark.parametrize("current, previous, current_cover, previous_cover, note", [
    (D("10"), D("0"), "complete", "complete", "the earlier value is zero"),
    (D("10"), D("-5"), "complete", "complete", "the earlier value is negative"),
    (D("10"), D("0"), "complete", "not_recorded", "the earlier period is not recorded"),
    (D("10"), D("5"), "complete", "partial", "one period is only partly recorded"),
    (D("10"), D("5"), "partial", "complete", "one period is only partly recorded"),
    (None, D("5"), "complete", "complete", "not defined for one of the periods"),
])
def test_no_misleading_percentage(current, previous, current_cover, previous_cover, note):
    result = calc.change(current, previous, current_cover, previous_cover)
    assert result["change_pct"] is None
    assert result["change_note"] == note


def test_a_margin_changes_in_points():
    result = calc.change(D("30"), D("25"), is_percentage=True)
    assert (result["change"], result["change_pct"]) == (D("5"), None)


def test_shares_and_ratios_are_not_defined_for_zero():
    assert calc.share(D("1"), D("0")) is None
    assert calc.share(D("1"), D("-3")) is None
    assert calc.share(D("49.83"), D("189.83")) == D("26.25")
    assert calc.ratio(D("1"), D("0")) is None
    assert calc.ratio(D("50"), D("75")) == D("0.67")


def test_tax_inside_a_refund():
    assert calc.tax_share(D("51.25"), D("336.00"), D("112.00")) == D("17.08")
    assert calc.tax_share(D("51.25"), D("336.00"), D("336.00")) == D("51.25")
    assert calc.tax_share(D("0"), D("0"), D("0")) == D("0.00")


def test_trend_needs_eight_weeks():
    assert calc.trend([D(n) for n in range(7)])["verdict"] == "not_enough_history"


def test_trend_verdicts():
    # Eight strictly rising values: S = 28, z = 27 / sqrt(65.33) = 3.34, p = 0.0008.
    rising = calc.trend([D(n) for n in range(8)])
    assert (rising["verdict"], rising["p_value"]) == ("consistent_rise", 0.0008)
    assert calc.trend([D(n) for n in range(8, 0, -1)])["verdict"] == "consistent_fall"
    assert calc.trend([D("5")] * 10)["verdict"] == "no_consistent_trend"
    assert calc.trend([D(n) for n in (5, 9, 4, 8, 5, 9, 4, 8)])["verdict"] == "no_consistent_trend"


@pytest.mark.parametrize("latest, expected", [
    (30, "unusually_high"),   # above every earlier week
    (2, "unusually_low"),     # below every earlier week
    (14, "usual"),            # inside the range
    (16, "usual"),            # above the range, but only 4 from the median of 12
])
def test_unusual_week(latest, expected):
    earlier = [D(n) for n in (10, 11, 12, 12, 12, 13, 14, 15)]
    assert calc.unusual(D(latest), earlier) == expected


def test_unusual_needs_eight_earlier_weeks():
    assert calc.unusual(D("50"), [D("1")] * 7) is None


def test_figures_as_text():
    assert calc.text(D("2.005"), "money") == "2.01"
    assert calc.text(D("3"), "quantity") == "3.000"
    assert calc.text(None, "money") is None
    assert calc.text(7, "count") == 7


def test_ranking_puts_missing_figures_last_in_both_directions():
    rows = [{"n": None}, {"n": 1}, {"n": 3}]
    assert [r["n"] for r in calc.ranked(rows, "n", True)] == [3, 1, None]
    assert [r["n"] for r in calc.ranked(rows, "n", False)] == [1, 3, None]

"""Turns period names into dates, in the store timezone.

The server does this, never a language model. Weeks start on Monday and quarters are
calendar quarters. An unfinished week, month or quarter is compared with the same
number of days at the start of the earlier one.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from apps.core import clock
from apps.core.errors import ServiceError

NAMES = [
    "today", "yesterday", "this_week", "last_week", "this_month", "last_month",
    "this_quarter", "last_quarter", "last_7_days", "last_30_days", "custom",
]
COMPARISONS = ["none", "previous_period", "previous_year", "custom"]
MAX_DAYS = 1096
COMPLETE, PARTIAL, NOT_RECORDED = "complete", "partial", "not_recorded"


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    name: str
    finished: bool

    @property
    def days(self):
        return (self.end - self.start).days + 1

    def as_dict(self):
        return {
            "name": self.name, "from": self.start, "to": self.end, "days": self.days,
            "finished": self.finished,
        }


def _month_start(day, months_back=0):
    month = day.year * 12 + day.month - 1 - months_back
    return date(month // 12, month % 12 + 1, 1)


def _quarter_start(day):
    return date(day.year, (day.month - 1) // 3 * 3 + 1, 1)


def _checked(start, end, name, max_days):
    today = clock.today()
    if start > end:
        raise ServiceError("The start date is after the end date.", details={"field": "from_date"})
    if end > today:
        raise ServiceError("The period cannot end in the future.", details={"field": "to_date"})
    if (end - start).days + 1 > max_days:
        raise ServiceError(f"The period may be at most {max_days} days.", details={"field": "period"})
    return Period(start, end, name, end < today)


def resolve(name, from_date=None, to_date=None, max_days=MAX_DAYS):
    if name not in NAMES:
        raise ServiceError("Unknown period.", details={"field": "period", "allowed": NAMES})
    if name == "custom":
        if from_date is None or to_date is None:
            raise ServiceError("A custom period needs a start and an end date.", details={"field": "period"})
        return _checked(from_date, to_date, name, max_days)
    if from_date is not None or to_date is not None:
        raise ServiceError("Dates can only be given with the custom period.", details={"field": "period"})

    today = clock.today()
    day = timedelta(days=1)
    monday = today - timedelta(days=today.weekday())
    month = _month_start(today)
    quarter = _quarter_start(today)
    start, end = {
        "today": (today, today),
        "yesterday": (today - day, today - day),
        "this_week": (monday, today),
        "last_week": (monday - 7 * day, monday - day),
        "this_month": (month, today),
        "last_month": (_month_start(today, 1), month - day),
        "this_quarter": (quarter, today),
        "last_quarter": (_quarter_start(quarter - day), quarter - day),
        "last_7_days": (today - 6 * day, today),
        "last_30_days": (today - 29 * day, today),
    }[name]
    return _checked(start, end, name, max_days)


def _year_earlier(day):
    try:
        return day.replace(year=day.year - 1)
    except ValueError:  # 29 February
        return day.replace(year=day.year - 1, day=28)


def comparison(period, kind, from_date=None, to_date=None):
    """Returns (earlier period, how it was chosen), or (None, "") when not comparing."""
    if kind not in COMPARISONS:
        raise ServiceError("Unknown comparison.", details={"field": "compare", "allowed": COMPARISONS})
    if kind != "custom" and (from_date is not None or to_date is not None):
        raise ServiceError("Comparison dates need the custom comparison.", details={"field": "compare"})
    if kind == "none":
        return None, ""
    if kind == "custom":
        if from_date is None or to_date is None:
            raise ServiceError("A custom comparison needs a start and an end date.", details={"field": "compare"})
        return _checked(from_date, to_date, "custom", MAX_DAYS), "chosen dates"
    if kind == "previous_year":
        earlier = _checked(_year_earlier(period.start), _year_earlier(period.end), "custom", MAX_DAYS + 1)
        return earlier, "the same dates one year earlier"

    day = timedelta(days=1)
    before = period.start - day  # the last day before this period
    elapsed = timedelta(days=period.days - 1)
    if period.name in ("this_week", "last_week"):
        start = period.start - 7 * day
        end = start + elapsed
        basis = "the same weekdays of the week before"
    elif period.name == "this_month":
        start = _month_start(before)
        end = min(start + elapsed, before)
        basis = "the same days of the month before"
    elif period.name == "last_month":
        start, end = _month_start(before), before
        basis = "the whole month before"
    elif period.name == "this_quarter":
        start = _quarter_start(before)
        end = min(start + elapsed, before)
        basis = "the same number of days of the quarter before"
    elif period.name == "last_quarter":
        start, end = _quarter_start(before), before
        basis = "the whole quarter before"
    else:
        start, end = before - elapsed, before
        basis = "the period of equal length just before"
    return Period(start, end, "custom", True), basis


def coverage(period, first_recorded):
    """How much of the period lies inside recorded history."""
    if first_recorded is None or period.end < first_recorded:
        return NOT_RECORDED
    return PARTIAL if period.start < first_recorded else COMPLETE

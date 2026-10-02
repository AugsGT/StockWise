"""Parsing and rounding of money, quantities and other input values."""

import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from apps.core.errors import ServiceError

CENT = Decimal("0.01")
ZERO = Decimal("0")
# Largest value that fits numeric(12, 3) and numeric(12, 2).
LIMIT = Decimal("999999999")
# Costs have 4 decimal places, so numeric(12, 4) holds less.
COST_LIMIT = Decimal("99999999")


def money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def _fail(field, message):
    raise ServiceError(f"{field} {message}", details={"field": field})


def parse_decimal(value, field, places, minimum=None, positive=False):
    """Returns a Decimal, rejecting NaN, infinity and too many decimal places."""
    if isinstance(value, bool) or value is None or str(value).strip() == "":
        _fail(field, "is required.")
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        _fail(field, "must be a number.")
    limit = COST_LIMIT if places > 3 else LIMIT
    if not number.is_finite() or abs(number) > limit:
        _fail(field, "is out of range.")
    if number != number.quantize(Decimal(1).scaleb(-places)):
        _fail(field, f"allows at most {places} decimal places.")
    if positive and number <= 0:
        _fail(field, "must be greater than zero.")
    if minimum is not None and number < minimum:
        _fail(field, f"must be at least {minimum}.")
    return number


def parse_int(value, field, minimum=None, maximum=10**12, required=True):
    if value is None or str(value).strip() == "":
        if required:
            _fail(field, "is required.")
        return None
    if isinstance(value, (bool, float)):
        _fail(field, "must be a whole number.")
    try:
        number = int(str(value).strip())
    except ValueError:
        _fail(field, "must be a whole number.")
    if abs(number) > maximum or (minimum is not None and number < minimum):
        _fail(field, "is out of range.")
    return number


def parse_date(value, field, required=False):
    if isinstance(value, datetime.date):
        return value
    if value is None or str(value).strip() == "":
        if required:
            _fail(field, "is required.")
        return None
    try:
        result = datetime.date.fromisoformat(str(value).strip())
    except ValueError:
        _fail(field, "must be a date (YYYY-MM-DD).")
    if not 2000 <= result.year <= 2200:
        _fail(field, "is out of range.")
    return result


def text(value, field, max_length=200, required=False):
    result = "" if value is None else str(value).strip()
    if required and not result:
        _fail(field, "is required.")
    if len(result) > max_length:
        _fail(field, f"is longer than {max_length} characters.")
    if "\x00" in result:
        _fail(field, "contains an invalid character.")
    return result


def choice(value, field, allowed):
    if value not in allowed:
        _fail(field, f"must be one of: {', '.join(allowed)}.")
    return value


def quantity_for(product, value, field="quantity", positive=True):
    """A quantity that respects the decimal places of the product's unit."""
    return parse_decimal(
        value, field, product.unit.decimal_places, positive=positive, minimum=None if positive else ZERO
    )

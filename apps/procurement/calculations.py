"""The replenishment formula from docs/design/PRODUCT_REQUIREMENTS.md section 6.1."""

from decimal import ROUND_CEILING, Decimal

ZERO = Decimal("0")


def round_up_to_multiple(quantity, multiple):
    return (quantity / multiple).to_integral_value(rounding=ROUND_CEILING) * multiple


def replenishment(forecast, safety_stock, available, outstanding, min_order, multiple):
    """Returns (raw quantity, quantity to order)."""
    raw = max(ZERO, forecast + safety_stock - available - outstanding)
    if raw == 0:
        return raw, ZERO
    return raw, round_up_to_multiple(max(raw, min_order), multiple)

"""Expiry risk, as defined in docs/design/PRODUCT_REQUIREMENTS.md section 6.2. This is an estimate."""

from decimal import Decimal

HIGH, MEDIUM, LOW, UNKNOWN = "HIGH", "MEDIUM", "LOW", "UNKNOWN"
ZERO = Decimal("0")


def assess(batches, demand_through, high, medium):
    """`batches` is a list of (quantity, days_to_expiry or None) in FEFO order.
    `demand_through(days)` is forecast demand over that many days, or None if unknown.
    Returns one (excess quantity, level) per batch."""
    results = []
    sold_before = ZERO
    for quantity, days_left in batches:
        if days_left is None:
            # Never expires, but still absorbs demand after dated batches.
            results.append((ZERO, LOW))
            continue
        if demand_through is None:
            results.append((None, UNKNOWN))
            continue
        # Sellable from today through the expiry date inclusive.
        expected = min(quantity, max(ZERO, demand_through(days_left + 1) - sold_before))
        excess = quantity - expected
        ratio = excess / quantity
        level = HIGH if ratio >= high else MEDIUM if ratio >= medium else LOW
        results.append((excess, level))
        sold_before += expected
    return results

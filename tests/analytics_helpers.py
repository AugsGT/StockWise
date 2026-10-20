"""Helpers for the analytics tests. Dates are fixed, so expected figures can be written down."""

from datetime import date, datetime, time, timedelta

from django.utils import timezone

from apps.catalog import services as catalog
from apps.core import clock
from apps.sales import returns
from tests.conftest import key

# A Wednesday.
TODAY = date(2026, 3, 18)


def moment(day, hour=12, minute=0):
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))


def on(day, hour=12, minute=0):
    """Runs the block as if it were that moment."""
    return clock.freeze(moment(day, hour, minute))


def ago(days):
    return TODAY - timedelta(days=days)


def taxed_product(shop, sku, price, percent="18", **fields):
    """A product with its own tax rate."""
    rate = catalog.create_reference(shop.manager, "tax_rate", {"name": f"Tax {sku}", "percent": percent})
    product = shop.product(sku, price=price, **fields)
    return catalog.update_product(shop.manager, product.id, {"tax_rate_id": rate.id})


def give_back(shop, sale, qty, disposition="RESTOCK", line=None):
    line = line or sale.lines.get()
    return returns.create_return(
        shop.manager, sale.id, reason="test", refund_method="CASH", idempotency_key=key("return"),
        lines=[{"sale_line_id": line.id, "qty": str(qty), "disposition": disposition, "intact": True}],
    )


def row(result, **wanted):
    """The one row of a result whose columns match."""
    found = [item for item in result["items"] if all(item.get(k) == v for k, v in wanted.items())]
    assert len(found) == 1, f"{wanted} matched {len(found)} rows of {result['items']}"
    return found[0]


def value(result, name):
    return result["totals"][name]["value"]

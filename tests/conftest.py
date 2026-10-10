"""Shared fixtures. `shop` builds a small store through the real services."""

import itertools
from datetime import timedelta
from decimal import Decimal

import pytest

from apps.accounts import roles
from apps.accounts.models import User
from apps.catalog import services as catalog
from apps.core import clock
from apps.procurement import receiving
from apps.sales import services as sales
from apps.suppliers import services as suppliers

PASSWORD = "test-only-Passw0rd!"
_keys = itertools.count(1)


def key(prefix="test"):
    return f"{prefix}-{next(_keys)}"


def days(number):
    """The date `number` days from today."""
    return clock.today() + timedelta(days=number)


def make_user(role, username=None):
    return User.objects.create_user(
        username=username or f"{role.lower()}{next(_keys)}", password=PASSWORD, role=role
    )


class Shop:
    def __init__(self):
        self.admin = make_user(roles.ADMIN, "admin")
        self.manager = make_user(roles.MANAGER, "manager")
        self.cashier = make_user(roles.CASHIER, "cashier")
        self.stock = make_user(roles.STOCK, "stock")
        self.category = catalog.create_reference(self.manager, "category", {"name": "Dairy"})
        self.each = catalog.create_reference(self.manager, "unit", {"name": "each", "decimal_places": 0})
        self.kg = catalog.create_reference(self.manager, "unit", {"name": "kg", "decimal_places": 3})
        self.tax = catalog.create_reference(self.manager, "tax_rate", {"name": "Standard", "percent": "10"})
        self.supplier = suppliers.save_supplier(
            self.manager, {"name": "Fresh Co", "default_lead_time_days": 3}
        )

    def product(self, sku="MILK", price="2.20", unit=None, active=True, link=True, **fields):
        data = {
            "sku": sku, "name": f"Product {sku}", "category_id": self.category.id,
            "unit_id": (unit or self.each).id, "tax_rate_id": self.tax.id,
            "sell_price": price, "default_cost": "1", **fields,
        }
        product = catalog.create_product(self.manager, data)
        if active:
            product = catalog.set_status(self.manager, product.id, "ACTIVE")
        if link:
            suppliers.link_product(
                self.manager, self.supplier.id, product.id, unit_cost="1.00", is_preferred=True
            )
        return product

    def line(self, product, qty, expiry=30, cost="1.00", batch=None, **extra):
        return {
            "product_id": product.id, "qty": str(qty), "unit_cost": cost,
            "batch_number": batch or f"B{next(_keys)}",
            "expiry_date": "" if expiry is None else str(days(expiry)), **extra,
        }

    def receive(self, *lines, kind="DIRECT", actor=None, idempotency_key=None, ref=None, **extra):
        data = {
            "kind": kind, "supplier_id": self.supplier.id,
            "supplier_ref": ref or f"DN{next(_keys)}", "lines": list(lines), **extra,
        }
        return receiving.post_receipt(actor or self.manager, data, idempotency_key or key("receipt"))

    def stocked(self, product, qty, expiry=30, **extra):
        """Receives one batch and returns it."""
        receipt = self.receive(self.line(product, qty, expiry, **extra))
        return receipt.lines.get().batch

    def sell(self, product, qty, actor=None, idempotency_key=None, payment=None, **line):
        total = payment or str((Decimal(str(qty)) * product.sell_price).quantize(Decimal("0.01")) + 1000)
        return sales.checkout(
            actor or self.cashier,
            lines=[{"product_id": product.id, "qty": str(qty), **line}],
            payments=[{"method": "CASH", "amount": total}],
            idempotency_key=idempotency_key or key("sale"),
        )


@pytest.fixture(autouse=True)
def no_provider_from_local_configuration(settings):
    """Tests choose their own provider; the developer's .env must not."""
    settings.ASSISTANT_PROVIDER = "offline"
    settings.ASSISTANT_MODEL = "claude-opus-5-5"


@pytest.fixture
def shop(db):
    return Shop()


@pytest.fixture
def live_shop(transactional_db):
    """For tests that need real commits: commit-time checks and concurrency."""
    return Shop()

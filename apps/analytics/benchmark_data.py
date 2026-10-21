"""A small, fixed store for scoring the assistant's analytics answers.

Invented data, built through the real services on fixed dates, so that every run holds
the same figures. It is only ever written to an empty, disposable database.
"""

from datetime import date, datetime, time, timedelta

from django.utils import timezone

from apps.accounts import roles
from apps.accounts.models import User
from apps.catalog import services as catalog
from apps.catalog.models import Product
from apps.core import clock
from apps.core.errors import Conflict
from apps.core.models import Setting
from apps.forecasting import stats
from apps.inventory import services as inventory
from apps.procurement import receiving
from apps.procurement import services as orders
from apps.sales import returns
from apps.sales import services as sales
from apps.suppliers import services as suppliers

TODAY = date(2026, 3, 18)
DAYS = 100

# name: (category, selling price, supplier)
PRODUCTS = {
    "Fresh Milk": ("Dairy", "2.20", "Fresh Co"),
    "Greek Yogurt": ("Dairy", "3.30", "Fresh Co"),
    "Cheddar Cheese": ("Dairy", "6.60", "Fresh Co"),
    "White Bread": ("Bakery", "1.65", "Fresh Co"),
    "Butter Croissant": ("Bakery", "1.10", "Fresh Co"),
    "Orange Juice": ("Drinks", "3.85", "Dry Goods"),
    "Sparkling Water": ("Drinks", "1.10", "Dry Goods"),
}
# day number: {product: (quantity, unit cost)}
DELIVERIES = {
    0: {"Fresh Milk": (200, "1.10"), "Greek Yogurt": (150, "1.80"), "Cheddar Cheese": (40, "4.00"),
        "White Bread": (100, "0.90"), "Butter Croissant": (150, "0.40"), "Orange Juice": (450, "2.40"),
        "Sparkling Water": (60, "0.30")},
    45: {"Fresh Milk": (150, "1.10"), "Greek Yogurt": (150, "1.80"), "White Bread": (80, "0.90"),
         "Butter Croissant": (100, "0.40")},
    70: {"Fresh Milk": (120, "1.25"), "Greek Yogurt": (300, "1.95"), "Cheddar Cheese": (20, "4.20"),
         "White Bread": (60, "0.95")},
    90: {"Fresh Milk": (80, "1.35"), "Orange Juice": (20, "2.70"), "Butter Croissant": (60, "0.45")},
}


def moment(day=TODAY, hour=12):
    return timezone.make_aware(datetime.combine(day, time(hour)))


def _baskets(number, day):
    """The sales of one day, as lists of (product, quantity)."""
    yield [("Fresh Milk", 2), ("White Bread", 1)]
    yield [("Greek Yogurt", 1 + number // 20)]  # sells more and more
    juice = max(1, 6 - number // 16)  # sells less and less
    yield [("Orange Juice", juice + (2 if day.weekday() >= 5 else 0))]
    if number % 2 == 0:
        yield [("Butter Croissant", 3), ("Fresh Milk", 1)]
    if number % 3 == 0:
        yield [("Cheddar Cheese", 1)]


def build():
    """Writes the data and returns the manager who owns it."""
    if Product.objects.exists():
        raise Conflict("The benchmark data needs an empty, disposable database.")
    start = TODAY - timedelta(days=DAYS)
    with clock.freeze(moment(start, 7)):
        manager = User(username="benchmark_manager", role=roles.MANAGER)
        manager.set_unusable_password()
        manager.save()
        Setting.objects.create(key="data_source", value="SYNTHETIC", updated_by=manager)
        categories = {
            name: catalog.create_reference(manager, "category", {"name": name})
            for name in ("Dairy", "Bakery", "Drinks")
        }
        unit = catalog.create_reference(manager, "unit", {"name": "each", "decimal_places": 0})
        tax = catalog.create_reference(manager, "tax_rate", {"name": "Standard", "percent": "10"})
        sellers = {
            name: suppliers.save_supplier(manager, {"name": name, "default_lead_time_days": 3})
            for name in ("Fresh Co", "Dry Goods")
        }
        products = {}
        for number, (name, (category, price, seller)) in enumerate(PRODUCTS.items(), start=1):
            product = catalog.create_product(manager, {
                "sku": f"BM{number}", "name": name, "category_id": categories[category].id, "unit_id": unit.id,
                "tax_rate_id": tax.id, "sell_price": price, "default_cost": "1", "restock_returns": True,
            })
            products[name] = catalog.set_status(manager, product.id, "ACTIVE")
            suppliers.link_product(
                manager, sellers[seller].id, product.id, unit_cost=DELIVERIES[0][name][1], is_preferred=True
            )

    batches, sold = {}, []
    for number in range(DAYS + 1):
        day = start + timedelta(days=number)
        with clock.freeze(moment(day, 7)):
            if number in DELIVERIES:
                for seller, supplier in sellers.items():
                    lines = [
                        {"product_id": products[name].id, "qty": str(quantity), "unit_cost": cost,
                         "batch_number": f"{products[name].sku}-{number}",
                         "expiry_date": str(day + timedelta(days=400)), "mfg_date": ""}
                        for name, (quantity, cost) in DELIVERIES[number].items() if PRODUCTS[name][2] == seller
                    ]
                    if not lines:
                        continue
                    receipt = receiving.post_receipt(
                        manager,
                        {"kind": "DIRECT", "supplier_id": supplier.id, "supplier_ref": f"BM-{number}-{supplier.id}",
                         "lines": lines},
                        f"benchmark-receipt-{number}-{supplier.id}",
                    )
                    for line in receipt.lines.all():
                        batches[line.product_id] = line.batch
        for position, basket in enumerate(_baskets(number, day)):
            with clock.freeze(moment(day, 8 + position)):
                sold.append(sales.checkout(
                    manager, lines=[{"product_id": products[n].id, "qty": str(q)} for n, q in basket],
                    payments=[{"method": "CASH", "amount": "1000"}],
                    idempotency_key=f"benchmark-sale-{number}-{position}",
                ))

    # A few returns and losses, and one order still to arrive.
    for index, back in enumerate((40, 20, 3)):
        sale = sold[-back * 4]
        line = sale.lines.order_by("id").first()
        with clock.freeze(moment(timezone.localtime(sale.sold_at).date(), 18)):
            returns.create_return(
                manager, sale.id, reason="benchmark", refund_method="CASH",
                idempotency_key=f"benchmark-return-{index}",
                lines=[{"sale_line_id": line.id, "qty": "1", "disposition": "RESTOCK", "intact": True}],
            )
    with clock.freeze(moment(TODAY - timedelta(days=5), 18)):
        inventory.record_wastage(
            manager, batch_id=batches[products["White Bread"].id].id, qty="6", reason_code="DAMAGED",
            idempotency_key="benchmark-wastage",
        )
    with clock.freeze(moment(TODAY - timedelta(days=2), 15)):
        order = orders.create_order(
            manager, supplier_id=sellers["Fresh Co"].id, idempotency_key="benchmark-order",
            lines=[{"product_id": products["Fresh Milk"].id, "qty": "100", "unit_cost": "1.35"}],
        )
        orders.approve(manager, order.id, order.version)
    with clock.freeze(moment()):
        stats.rebuild()
    return manager

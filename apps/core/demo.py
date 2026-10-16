"""Made-up shop history for trying the system. Never store data.

Everything is created through the normal services with the clock set to past days. The
installation is permanently marked as synthetic, so no model trained on it can be
activated.
"""

import math
from datetime import datetime, time, timedelta

import numpy as np
from django.utils import timezone

from apps.catalog import services as catalog
from apps.catalog.models import Product
from apps.core import clock
from apps.core.errors import ServiceError
from apps.core.models import Setting
from apps.expiry import services as expiry
from apps.inventory import queries as stock
from apps.inventory import services as inventory
from apps.inventory.models import Batch
from apps.procurement import receiving
from apps.sales import services as sales
from apps.suppliers import services as suppliers

SEED = 7
# sku, name, category, unit, price, cost, mean daily units, shelf life in days (None: no expiry)
PRODUCTS = [
    ("DEMO-MILK", "Demo milk 1 l", "Dairy", "each", "1.80", "1.10", 14, 12),
    ("DEMO-YOG", "Demo yoghurt 500 g", "Dairy", "each", "2.40", "1.50", 7, 20),
    ("DEMO-CHEESE", "Demo cheese 200 g", "Dairy", "each", "3.90", "2.60", 3, 45),
    ("DEMO-BREAD", "Demo bread loaf", "Bakery", "each", "2.10", "1.20", 18, 4),
    ("DEMO-ROLL", "Demo bread rolls", "Bakery", "each", "1.60", "0.80", 9, 3),
    ("DEMO-APPLE", "Demo apples", "Produce", "kg", "3.20", "1.90", 11, 14),
    ("DEMO-BANANA", "Demo bananas", "Produce", "kg", "2.20", "1.30", 13, 7),
    ("DEMO-RICE", "Demo rice 2 kg", "Grocery", "each", "5.50", "3.80", 4, None),
    ("DEMO-PASTA", "Demo pasta 500 g", "Grocery", "each", "1.40", "0.85", 8, None),
    ("DEMO-SOAP", "Demo hand soap", "Household", "each", "2.70", "1.60", 2, None),
]
# Monday to Sunday.
WEEKDAY = [0.85, 0.8, 0.9, 1.0, 1.2, 1.4, 1.1]


def _moment(day, hour):
    return timezone.make_aware(datetime.combine(day, time(hour)))


def load(admin, days):
    if Product.objects.exists():
        raise ServiceError("Demonstration data can only be loaded into an empty installation.")
    if not admin.can("users.manage"):
        raise ServiceError("Name an active administrator.")
    generator = np.random.default_rng(SEED)
    today = clock.today()
    first = today - timedelta(days=days)
    Setting.objects.update_or_create(key="data_source", defaults={"value": "SYNTHETIC", "updated_by": admin})

    with clock.freeze(_moment(first, 6)):
        categories = {
            name: catalog.create_reference(admin, "category", {"name": name})
            for name in dict.fromkeys(row[2] for row in PRODUCTS)
        }
        units = {
            "each": catalog.create_reference(admin, "unit", {"name": "each", "decimal_places": 0}),
            "kg": catalog.create_reference(admin, "unit", {"name": "kg", "decimal_places": 3}),
        }
        tax = catalog.create_reference(admin, "tax_rate", {"name": "Demo 5%", "percent": "5"})
        supplier = suppliers.save_supplier(
            admin, {"name": "Demo Wholesale (synthetic)", "default_lead_time_days": 2}
        )
        items = []
        for sku, name, category, unit, price, cost, mean, shelf in PRODUCTS:
            product = catalog.create_product(admin, {
                "sku": sku, "name": name, "category_id": categories[category].id, "unit_id": units[unit].id,
                "tax_rate_id": tax.id, "sell_price": price, "default_cost": cost,
                "safety_stock": str(mean), "reorder_point": str(mean * 3),
                "tracks_expiry": shelf is not None,
            })
            product = catalog.set_status(admin, product.id, "ACTIVE")
            suppliers.link_product(admin, supplier.id, product.id, unit_cost=cost, is_preferred=True)
            items.append((product, cost, mean, shelf))

    counter = 0
    for offset in range(days):
        day = first + timedelta(days=offset)
        with clock.freeze(_moment(day, 7)):
            for batch in Batch.objects.filter(qty_remaining__gt=0, expiry_date__lt=day):
                counter += 1
                inventory.record_wastage(
                    admin, batch_id=batch.id, qty=str(batch.qty_remaining), reason_code="EXPIRED",
                    notes="Demonstration data", idempotency_key=f"demo-waste-{counter}",
                )
            available = stock.available_by_product([item[0].id for item in items], day)
            lines = []
            for product, cost, mean, shelf in items:
                # Restock when under about three days of sales, sometimes not at all.
                if available.get(product.id, 0) < mean * 3 and generator.random() > 0.06:
                    quantity = int(mean * (min(shelf or 14, 7) if shelf else 14) * 0.8) + 1
                    counter += 1
                    lines.append({
                        "product_id": product.id, "qty": str(quantity), "unit_cost": cost,
                        "batch_number": f"D{counter}",
                        "expiry_date": str(day + timedelta(days=shelf)) if shelf else "",
                    })
            if lines:
                receiving.post_receipt(
                    admin, {"kind": "DIRECT", "supplier_id": supplier.id, "supplier_ref": f"DEMO-{offset}",
                            "lines": lines, "note": "Demonstration data"},
                    f"demo-receipt-{offset}",
                )
        with clock.freeze(_moment(day, 13)):
            available = stock.available_by_product([item[0].id for item in items], day)
            season = 1 + 0.15 * math.sin(2 * math.pi * offset / 91)
            for product, cost, mean, shelf in items:
                wanted = int(generator.poisson(mean * WEEKDAY[day.weekday()] * season))
                quantity = min(wanted, int(available.get(product.id, 0)))
                if quantity <= 0:
                    continue
                total = quantity * product.sell_price
                sales.checkout(
                    admin, lines=[{"product_id": product.id, "qty": str(quantity)}],
                    # Enough cash to cover the total with tax added or included.
                    payments=[{"method": "CASH", "amount": str((total * 2).quantize(total))}],
                    idempotency_key=f"demo-sale-{offset}-{product.id}",
                )
    expiry.run_check()
    return {"products": len(items), "days": days}

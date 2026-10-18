"""Times barcode lookup, checkout and large pages against NFR-2 and NFR-3.

It CREATES 20,000 products, stock and sales. Run it only against an empty, disposable
database that a running server uses: it stops if any product already exists.

    PERF_URL=http://127.0.0.1:8000 PERF_ADMIN=<administrator> PERF_PASSWORD=<its password> \
        uv run python scripts/perf_check.py

The environment must hold the same application settings as the server.
"""

import logging
import os
import random
import sys
import time
import uuid
from datetime import timedelta
from pathlib import Path

import django
import httpx2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from apps.accounts.models import User  # noqa: E402
from apps.catalog import services as catalog  # noqa: E402
from apps.catalog.models import Product, ProductBarcode  # noqa: E402
from apps.core import clock  # noqa: E402
from apps.procurement import receiving  # noqa: E402
from apps.suppliers import services as suppliers  # noqa: E402

PRODUCTS = 20_000
CART_LINES = 30
LOOKUPS = 500
CHECKOUTS = 100


def seed(admin):
    category = catalog.create_reference(admin, "category", {"name": "Load test"})
    unit = catalog.create_reference(admin, "unit", {"name": "piece", "decimal_places": 0})
    tax = catalog.create_reference(admin, "tax_rate", {"name": "Load test", "percent": "10"})
    products = Product.objects.bulk_create([
        Product(sku=f"LOAD-{n:05}", name=f"Load test product {n:05}", category=category, unit=unit,
                tax_rate=tax, sell_price="1.50", default_cost="1", status=Product.ACTIVE)
        for n in range(PRODUCTS)
    ], batch_size=2000)
    ProductBarcode.objects.bulk_create(
        [ProductBarcode(product=p, barcode=f"{n:013}") for n, p in enumerate(products)], batch_size=2000
    )
    supplier = suppliers.save_supplier(admin, {"name": "Load test supplier", "default_lead_time_days": 2})
    stocked = random.sample(products, CART_LINES)
    expiry = str(clock.today() + timedelta(days=90))
    receiving.post_receipt(admin, {
        "kind": "OPENING", "supplier_id": supplier.id, "supplier_ref": "LOAD",
        "lines": [{"product_id": p.id, "qty": str(CHECKOUTS), "unit_cost": "1", "batch_number": "L1",
                   "expiry_date": expiry} for p in stocked],
    }, uuid.uuid4().hex)
    return stocked


def timed(http, method, path, expect, **options):
    started = time.perf_counter()
    response = http.request(method, path, **options)
    elapsed = (time.perf_counter() - started) * 1000
    if response.status_code != expect:
        sys.exit(f"FAILED: {method} {path} gave {response.status_code}: {response.text[:400]}")
    return elapsed, len(response.content)


def summary(name, times):
    ordered = sorted(times)
    at = lambda share: ordered[min(len(ordered) - 1, int(len(ordered) * share))]  # noqa: E731
    print(f"{name}: {len(ordered)} requests, median {at(0.5):.0f} ms, "
          f"95th percentile {at(0.95):.0f} ms, slowest {ordered[-1]:.0f} ms")


def main():
    if Product.objects.exists():
        sys.exit("Stopped: this database already holds products. Use an empty, disposable database.")
    logging.getLogger("httpx2").setLevel(logging.WARNING)  # one line per request otherwise
    random.seed(1)
    stocked = seed(User.objects.get(username=os.environ["PERF_ADMIN"]))
    print(f"{PRODUCTS} products created.")

    http = httpx2.Client(base_url=os.environ["PERF_URL"].rstrip("/"), timeout=120)
    http.get("/login/")
    timed(http, "POST", "/login/", 302, data={
        "username": os.environ["PERF_ADMIN"], "password": os.environ["PERF_PASSWORD"],
        "csrfmiddlewaretoken": http.cookies.get("csrftoken"),
    })

    codes = [f"{random.randrange(PRODUCTS):013}" for _ in range(LOOKUPS)]
    summary("Barcode lookup", [
        timed(http, "GET", "/api/v1/products/lookup", 200, params={"code": code})[0] for code in codes
    ])

    lines = [{"product_id": p.id, "qty": "1"} for p in stocked]
    sales = []
    for _ in range(CHECKOUTS):
        headers = {"X-CSRFToken": http.cookies.get("csrftoken"), "Idempotency-Key": uuid.uuid4().hex}
        body = {"lines": lines, "payments": [{"method": "CASH", "amount": "100"}]}
        sales.append(timed(http, "POST", "/api/v1/sales", 201, json=body, headers=headers)[0])
    summary(f"Checkout of {CART_LINES} lines", sales)

    for path in ["/", "/products/", "/stock/", "/receipts/new/", "/wastage/", "/replenishment/",
                 "/forecasting/", "/reports/", "/stocktakes/", "/orders/new/"]:
        response = http.get(path)
        elapsed = response.elapsed.total_seconds() * 1000
        print(f"{path}: status {response.status_code}, {elapsed:.0f} ms, {len(response.content) / 1024:.0f} KB")


if __name__ == "__main__":
    main()

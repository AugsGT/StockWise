"""Compares the shortage investigation with the situations planted by the generator.

The data is invented and its generator was written in the same project, so this shows
only whether the rules find planted patterns. It says nothing about a real store.
"""

import json
import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from apps.accounts import roles
from apps.accounts.models import User
from apps.catalog.models import Product
from apps.procurement import shortage
from apps.procurement.models import POLine

SUPPLY = {"ORDER_OVERDUE", "LATE_DELIVERY", "SHORT_DELIVERY"}


class Command(BaseCommand):
    help = "Score the shortage rules against a generated history in a database ending in _demo."

    def add_arguments(self, parser):
        parser.add_argument("truth", type=Path, help="The ground_truth.json of this database's history.")
        parser.add_argument("--output", type=Path, help="Write the counts to this JSON file.")

    def handle(self, *args, **options):
        if not connection.settings_dict["NAME"].endswith("_demo"):
            raise CommandError("Run this on a database ending in _demo.")
        truth = json.loads(options["truth"].read_text(encoding="utf-8"))
        planted = {entry["type"]: entry for entry in truth["scenarios"]}

        def skus(kind):
            return {item["sku"] for item in planted.get(kind, {}).get("products", [])}

        user = User.objects.filter(role__in=[roles.MANAGER, roles.ADMIN], is_active=True).first()
        results, slowest = {}, 0.0
        for product in Product.objects.filter(status=Product.ACTIVE).order_by("sku"):
            started = time.monotonic()
            result = shortage.investigate(user, product.id)
            slowest = max(slowest, time.monotonic() - started)
            results[product.sku] = result

        def supported(sku):
            return {f["code"] for f in results[sku]["findings"] if f["verdict"] == shortage.SUPPORTED}

        def low(sku):
            return results[sku]["premise"]["verdict"] == shortage.LOW

        # Only products that were really on a delayed order can show the delay.
        delayed = set(
            POLine.objects.filter(purchase_order__number__in=planted.get("supplier_disruption", {}).get("orders", []))
            .values_list("product__sku", flat=True)
        ) & set(results)
        checks = {
            "DEMAND_UP for planted demand spikes": (
                skus("demand_spike"), lambda s: "DEMAND_UP" in supported(s),
                skus("demand_spike") | skus("stock_out") | skus("promotion"),
            ),
            "a supply finding for products on a disrupted order": (
                delayed, lambda s: bool(SUPPLY & supported(s)), skus("supplier_disruption"),
            ),
            "LOW for planted stock-outs": (skus("stock_out"), low, skus("stock_out")),
            "LOW and NO_ORDER_PLACED for planted stock-outs": (
                skus("stock_out"), lambda s: low(s) and "NO_ORDER_PLACED" in supported(s), skus("stock_out"),
            ),
        }
        counts = {}
        for name, (positives, found, excluded) in checks.items():
            positives &= set(results)
            others = set(results) - excluded
            counts[name] = {
                "planted_found": sum(map(found, positives)), "planted": len(positives),
                "others_flagged": sum(map(found, others)), "others": len(others),
            }
        summary = {"products": len(results), "slowest_seconds": round(slowest, 2), "checks": counts}
        for name, c in counts.items():
            self.stdout.write(
                f"{name}: {c['planted_found']}/{c['planted']} planted, "
                f"{c['others_flagged']}/{c['others']} of the others"
            )
        self.stdout.write(f"{len(results)} products, slowest investigation {slowest:.2f}s")
        if options["output"]:
            options["output"].write_text(json.dumps(summary, indent=1), encoding="utf-8")

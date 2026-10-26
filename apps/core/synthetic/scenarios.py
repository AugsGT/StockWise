"""The controlled situations put into the history, and what should be able to detect them.

Days are positions in the run: 0 is the first day, `config.days - 1` the last. The record
built here is the ground truth. It is written to a file, never to the database, so the
assistant cannot read it.
"""

from datetime import timedelta
from decimal import Decimal

from apps.core.synthetic.catalogue import AFFINITIES

COST_RISE = Decimal("1.15")
PROMOTION_DISCOUNT = Decimal("0.10")


class Scenarios:
    def __init__(self, config, store):
        self.config = config
        self.store = store
        days = config.days
        self.first_day = config.end_date - timedelta(days=days - 1)
        self.chosen = set(config.scenarios)
        taken = set()

        def pick(count, wanted, key):
            """Chooses products for one scenario that no other scenario uses."""
            matches = sorted(
                (i for i, item in enumerate(store.items) if i not in taken and wanted(item)), key=key
            )[:count]
            taken.update(matches)
            return matches

        def by_popularity(i):
            return -store.items[i].popularity

        # Bought-together pairs: the first product of each item.
        first = {}
        for i, item in enumerate(store.items):
            first.setdefault(item.item_name, i)
        self.pairs = [(first[a], first[b]) for a, b in AFFINITIES if a in first and b in first]
        self.promoted = [i for pair in self.pairs[:2] for i in pair]
        taken.update(i for pair in self.pairs for i in pair)

        self.disrupted_supplier = 0
        self.dearer_supplier = 1
        self.disruption_start = days - max(10, min(45, days // 3))
        self.spike_start = days - max(4, min(14, days // 4))
        self.stock_out_start = days - max(6, min(21, days // 3))
        self.cost_day = days // 2
        self.exposure_day = days - 3
        self.count_day = days - max(3, min(10, days // 8))
        self.promotion_start = int(days * 0.55)
        self.promotion_end = self.promotion_start + max(5, min(14, days // 6)) - 1

        long_life = lambda item: (item.shelf is None or item.shelf >= 90) and item.supplier != self.disrupted_supplier
        self.spiked = pick(3, long_life, by_popularity)
        self.run_out = pick(2, long_life, by_popularity)
        self.slow = pick(4, long_life, lambda i: -i)
        self.exposed = pick(3, lambda item: item.shelf is not None and item.shelf <= 14, lambda i: -i)
        # Slower sellers, so there is still stock on the shelf to miscount.
        self.miscounted = pick(2, long_life, lambda i: store.items[i].popularity)
        for i in self.slow if self.active("slow_moving") else []:
            store.items[i].rate *= 0.02
            store.items[i].popularity *= 0.02
        self.orders = []  # numbers of orders the disruption touched
        self.lost_units = {}  # product position: demand that found no stock

    def active(self, name):
        return name in self.chosen

    def date(self, day):
        return self.first_day + timedelta(days=day)

    def demand_factor(self, i, day):
        factor = 1.0
        if self.active("demand_spike") and i in self.spiked and day >= self.spike_start:
            factor *= 2.8
        if self.active("stock_out") and i in self.run_out and day >= self.stock_out_start:
            factor *= 1.8
        if self.on_promotion(i, day):
            factor *= 1.9
        return factor

    def on_promotion(self, i, day):
        return (
            self.active("promotion") and i in self.promoted
            and self.promotion_start <= day <= self.promotion_end
        )

    def disrupted(self, supplier, day):
        return (
            self.active("supplier_disruption") and supplier == self.disrupted_supplier
            and day >= self.disruption_start
        )

    def reorder_held(self, i, day):
        """Replenishment held back, so demand runs the shelf empty."""
        return self.active("stock_out") and i in self.run_out and day >= self.stock_out_start

    def ground_truth(self):
        end = self.config.days - 1
        items = self.store.items
        supplier_name = lambda n: self.store.suppliers[n].supplier.name

        def entry(name, products, start, last, effect, detection, suppliers=(), orders=()):
            return {
                "id": f"SCN-{name}", "type": name,
                "products": [{"sku": items[i].product.sku, "name": items[i].product.name} for i in products],
                "suppliers": [supplier_name(n) for n in suppliers],
                "orders": list(orders),
                "from": str(self.date(start)), "to": str(self.date(last)),
                "expected_effect": effect, "expected_detection": detection,
            }

        all_entries = {
            "supplier_disruption": entry(
                "supplier_disruption",
                [i for i, item in enumerate(items) if item.supplier == self.disrupted_supplier],
                self.disruption_start, end,
                "Deliveries 6 to 10 days late and often incomplete.",
                "Overdue and part-received orders; a higher delayed share than other suppliers.",
                [self.disrupted_supplier], self.orders,
            ),
            "demand_spike": entry(
                "demand_spike", self.spiked, self.spike_start, end,
                "Demand about 2.8 times higher.", "Sales growth and fewer days of cover.",
            ),
            "expiry_exposure": entry(
                "expiry_exposure", self.exposed, self.exposure_day, end,
                "A large delivery that expires within days of the end of the history.",
                "High expiry risk and value at risk.",
            ),
            "slow_moving": entry(
                "slow_moving", self.slow, 0, end,
                "Almost no demand while stock is held.", "Few sales against stock on hand.",
            ),
            "stock_out": entry(
                "stock_out", self.run_out, self.stock_out_start, end,
                "Demand rises and nothing is reordered.", "Days out of stock.",
            ),
            "cost_increase": entry(
                "cost_increase",
                [i for i, item in enumerate(items) if item.supplier == self.dearer_supplier],
                self.cost_day, end,
                f"Supplier unit costs multiplied by {COST_RISE}.",
                "Higher unit cost on later deliveries; lower margin.", [self.dearer_supplier],
            ),
            "inventory_discrepancy": entry(
                "inventory_discrepancy", self.miscounted, self.count_day, self.count_day,
                "A stocktake finds fewer units than recorded.", "Negative stocktake adjustments.",
            ),
            "promotion": entry(
                "promotion", self.promoted, self.promotion_start, self.promotion_end,
                "A 10% manager discount with higher demand; the products are bought together.",
                "Discount totals in the period and product pairs in the same sales.",
            ),
        }
        result = [value for name, value in all_entries.items() if self.active(name)]
        lost = {items[i].product.sku: units for i, units in sorted(self.lost_units.items())}
        return {"scenarios": result, "lost_demand_units_by_sku": lost}

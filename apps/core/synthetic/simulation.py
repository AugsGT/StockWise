"""The shop's days, one after another, through the normal services."""

import math
from collections import defaultdict, deque
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.core import clock, values
from apps.core.synthetic.scenarios import COST_RISE, PROMOTION_DISCOUNT
from apps.inventory import queries as stock_queries
from apps.inventory import services as inventory
from apps.inventory.models import Batch
from apps.procurement import calculations, receiving
from apps.procurement import services as procurement
from apps.sales import pricing, returns
from apps.sales import services as sales
from apps.sales.models import SaleLine
from apps.stocktake import services as stocktake
from apps.suppliers import services as suppliers
from apps.suppliers.models import SupplierProduct

WEEKDAY = [0.85, 0.80, 0.90, 1.00, 1.20, 1.40, 1.10]  # Monday to Sunday
TAX_PERCENT = Decimal("5")
STOCKTAKE_EVERY = 45


def moment(day, hour, minute=0):
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))


class Simulation:
    def __init__(self, config, store, scenarios, demand_rng, event_rng):
        self.config = config
        self.store = store
        self.scenarios = scenarios
        self.demand_rng = demand_rng  # what shoppers do
        self.event_rng = event_rng  # deliveries, returns, damage
        self.ids = [item.product.id for item in store.items]
        self.position = {item.product.id: i for i, item in enumerate(store.items)}
        self.partner = dict(scenarios.pairs)
        self.recent = [deque(maxlen=14) for _ in store.items]  # units wanted a day
        self.available = {}  # product position: sellable units
        self.on_order = defaultdict(Decimal)  # product position: units not yet delivered
        self.deliveries = defaultdict(list)  # day: [(order id, share of what is open)]
        self.returns_due = defaultdict(list)  # day: [sale]
        self.counter = 0

    def key(self, kind):
        self.counter += 1
        return f"syn-{kind}-{self.counter}"

    def chance(self, probability):
        return self.event_rng.random() < probability

    # Opening stock

    def opening_stock(self):
        day = self.scenarios.date(0)
        lines = []
        for i, item in enumerate(self.store.items):
            cover = min(10, item.shelf * 0.7) if item.shelf else 21
            quantity = math.ceil(item.rate * cover) + math.ceil(item.rate * 2) + 2
            if i in self.scenarios.slow:
                quantity = 30
            expiry = str(day + timedelta(days=item.shelf)) if item.shelf else ""
            lines.append(self._line(item, quantity, expiry, item.cost))
        with clock.freeze(moment(day, 5)):
            for start in range(0, len(lines), 100):
                receiving.post_receipt(
                    self.store.manager,
                    {"kind": "OPENING", "lines": lines[start:start + 100], "note": "Synthetic opening stock"},
                    self.key("opening"),
                )

    def _line(self, item, quantity, expiry, cost):
        return {
            "product_id": item.product.id, "qty": str(quantity), "unit_cost": str(cost),
            "batch_number": self.key("batch"), "expiry_date": expiry,
        }

    # One day

    @transaction.atomic
    def run_day(self, day):
        date = self.scenarios.date(day)
        if self.scenarios.active("cost_increase") and day == self.scenarios.cost_day:
            with clock.freeze(moment(date, 5)):
                self._raise_costs()
        with clock.freeze(moment(date, 6)):
            self._receive_due(day, date)
        with clock.freeze(moment(date, 6, 30)):
            self._dispose_expired(date)
            if self.scenarios.active("expiry_exposure") and day == self.scenarios.exposure_day:
                self._overstock()
        on_hand = stock_queries.available_by_product(self.ids, date)
        self.available = {i: on_hand.get(pid, Decimal("0")) for i, pid in enumerate(self.ids)}
        with clock.freeze(moment(date, 7)):
            self._reorder(day, date)
        self._sell(day, date)
        with clock.freeze(moment(date, 21, 10)):
            self._return(day, date)
        with clock.freeze(moment(date, 21, 30)):
            self._damage()
            self._stocktake(day, date)

    def _raise_costs(self):
        supplier = self.store.suppliers[self.scenarios.dearer_supplier].supplier
        for link in SupplierProduct.objects.filter(supplier=supplier, is_preferred=True).order_by("product_id"):
            cost = (link.unit_cost * COST_RISE).quantize(Decimal("0.0001"))
            suppliers.link_product(
                self.store.manager, supplier.id, link.product_id, unit_cost=str(cost),
                min_order_qty=str(link.min_order_qty), order_multiple=str(link.order_multiple),
                is_preferred=True,
            )

    def _overstock(self):
        expiry = str(self.config.end_date + timedelta(days=5))
        for i in self.scenarios.exposed:
            item = self.store.items[i]
            quantity = math.ceil(item.rate * 40) + 20
            receiving.post_receipt(self.store.manager, {
                "kind": "DIRECT", "supplier_id": self.store.suppliers[item.supplier].supplier.id,
                "supplier_ref": self.key("note"), "lines": [self._line(item, quantity, expiry, item.cost)],
            }, self.key("receipt"))

    # Procurement

    def _reorder(self, day, date):
        wanted = defaultdict(list)  # supplier position: [(product position, quantity)]
        links = {
            link.product_id: link for link in SupplierProduct.objects.filter(
                product_id__in=self.ids, is_preferred=True
            )
        }
        for i, item in enumerate(self.store.items):
            if i in self.scenarios.slow or self.scenarios.reorder_held(i, day):
                continue
            profile = self.store.suppliers[item.supplier]
            recent = self.recent[i]
            rate = sum(recent) / len(recent) if len(recent) >= 7 else item.rate
            reorder_level = rate * (profile.lead_days + 2) + 1
            if float(self.available[i] + self.on_order[i]) >= reorder_level:
                continue
            cover = min(10, item.shelf * 0.6) if item.shelf else 14
            target = Decimal(math.ceil(rate * (profile.lead_days + cover) + 2))
            link = links[item.product.id]
            _, quantity = calculations.replenishment(
                target, Decimal("0"), self.available[i], self.on_order[i],
                link.min_order_qty, link.order_multiple,
            )
            if quantity > 0:
                wanted[item.supplier].append((i, math.ceil(quantity)))
        for position, lines in sorted(wanted.items()):
            self._order(day, date, position, lines[:100])

    def _order(self, day, date, position, lines):
        profile = self.store.suppliers[position]
        manager = self.store.manager
        order = procurement.create_order(
            manager, supplier_id=profile.supplier.id, idempotency_key=self.key("po"),
            lines=[{"product_id": self.ids[i], "qty": str(quantity)} for i, quantity in lines],
        )
        procurement.approve(manager, order.id, order.version)
        expected = date + timedelta(days=profile.lead_days)
        procurement.mark_submitted(manager, order.id, str(expected))
        procurement.confirm(manager, order.id)
        if self.chance(profile.cancel_chance):
            procurement.cancel(manager, order.id, "Supplier could not fulfil the order")
            return
        for i, quantity in lines:
            self.on_order[i] += quantity

        late = int(self.event_rng.integers(1, 3)) if self.chance(profile.late_chance) else 0
        share = 1.0
        if self.chance(profile.partial_chance):
            share = float(self.event_rng.uniform(0.5, 0.85))
        if self.scenarios.disrupted(position, day):
            late = int(self.event_rng.integers(6, 11))
            share = float(self.event_rng.uniform(0.4, 0.7)) if self.chance(0.6) else 1.0
            self.scenarios.orders.append(order.number)
        self.deliveries[day + profile.lead_days + late].append((order.id, share))

    def _receive_due(self, day, date):
        for order_id, share in self.deliveries.pop(day, []):
            order = procurement.PurchaseOrder.objects.get(id=order_id)
            lines, open_lines = [], []
            for line in order.lines.select_related("product__unit").order_by("id"):
                left = line.ordered_qty - line.received_qty
                if left <= 0:
                    continue
                i = self.position[line.product_id]
                item = self.store.items[i]
                quantity = left if share >= 1 else min(left, Decimal(math.ceil(float(left) * share)))
                expiry = str(date + timedelta(days=item.shelf)) if item.shelf else ""
                lines.append({"po_line_id": line.id, **self._line(item, quantity, expiry, line.unit_cost)})
                self.on_order[i] -= quantity
                if quantity < left:
                    open_lines.append((i, left - quantity))
            if not lines:  # a short delivery was rounded up to the whole order
                continue
            receiving.post_receipt(
                self.store.stock,
                {"kind": "PO", "purchase_order_id": order.id, "supplier_ref": self.key("note"), "lines": lines},
                self.key("receipt"),
            )
            if open_lines:
                if self.chance(0.6):  # the rest follows
                    self.deliveries[day + int(self.event_rng.integers(2, 6))].append((order_id, 1.0))
                else:
                    procurement.close(self.store.manager, order_id, "Rest of the order will not be sent")
                    for i, rest in open_lines:
                        self.on_order[i] -= rest

    # Sales

    def _weights(self, day, date):
        """Today's relative demand for each product."""
        weekend = date.weekday() >= 5
        day_of_year = date.timetuple().tm_yday
        weights = []
        for i, item in enumerate(self.store.items):
            season = 1 + item.swing * math.cos(2 * math.pi * (day_of_year - item.peak) / 365)
            weight = item.popularity * season * self.scenarios.demand_factor(i, day)
            weights.append(weight * (item.weekend if weekend else 1))
        return weights

    def _sell(self, day, date):
        rng = self.demand_rng
        weights = self._weights(day, date)
        base = sum(item.popularity for item in self.store.items)
        total = sum(weights)
        expected = self.config.sales_per_day * WEEKDAY[date.weekday()] * total / base
        shares = [weight / total for weight in weights]
        count = int(rng.poisson(expected))
        seconds = sorted(int(s) for s in rng.integers(0, 12 * 3600, count))
        wanted_today = [0.0] * len(self.store.items)
        opening = moment(date, 8)
        for second in seconds:
            at = opening + timedelta(seconds=second)
            basket = self._basket(day, shares, wanted_today)
            if basket:
                with clock.freeze(at):
                    self._checkout(day, basket)
        for i, units in enumerate(wanted_today):
            self.recent[i].append(units)

    def _basket(self, day, shares, wanted_today):
        """{product position: quantity} limited to what is on the shelf."""
        rng = self.demand_rng
        size = min(1 + int(rng.poisson(1.2)), len(shares))
        chosen = [int(i) for i in rng.choice(len(shares), size=size, replace=False, p=shares)]
        for i in list(chosen):
            j = self.partner.get(i)
            likely = 0.7 if self.scenarios.on_promotion(i, day) else 0.45
            if j is not None and j not in chosen and rng.random() < likely:
                chosen.append(j)
        basket = {}
        for i in chosen:
            if self.store.items[i].is_kg:
                quantity = Decimal(f"{max(0.1, rng.gamma(3, 0.4)):.3f}")
            else:
                quantity = Decimal(1 + int(rng.poisson(0.35)))
            wanted_today[i] += float(quantity)
            have = self.available[i]
            if have < quantity:
                self.scenarios.lost_units[i] = self.scenarios.lost_units.get(i, 0) + float(quantity - have)
                quantity = have
            if quantity > 0:
                basket[i] = quantity
                self.available[i] -= quantity
        return basket

    def _checkout(self, day, basket):
        lines, total, discounted = [], Decimal("0"), False
        for i, quantity in basket.items():
            price = self.store.items[i].product.sell_price
            gross = values.money(quantity * price)
            discount = values.money(gross * PROMOTION_DISCOUNT) if self.scenarios.on_promotion(i, day) else Decimal("0")
            amounts = pricing.line_amounts(quantity, price, discount, TAX_PERCENT, True)
            total += amounts["line_total"]
            line = {"product_id": self.ids[i], "qty": str(quantity)}
            if discount:
                line["discount"] = str(discount)
                discounted = True
            lines.append(line)

        method = ("CASH", "CARD", "DIGITAL")[int(self.demand_rng.choice(3, p=[0.45, 0.35, 0.2]))]
        paid = Decimal(math.ceil(total)) if method == "CASH" else total
        payments = [{"method": method, "amount": str(paid)}] if total > 0 else []
        cashier = self.store.cashiers[int(self.event_rng.integers(len(self.store.cashiers)))]
        # Only a manager may give the promotion discount.
        sale = sales.checkout(
            self.store.manager if discounted else cashier,
            lines=lines, payments=payments, idempotency_key=self.key("sale"),
        )
        if self.chance(0.004):
            sales.cancel_sale(self.store.manager, sale.id, "Customer changed their mind at the till")
            for i, quantity in basket.items():
                self.available[i] += quantity
        elif self.chance(0.012):
            self.returns_due[day + int(self.event_rng.integers(0, 5))].append(sale.id)

    def _return(self, day, date):
        for sale_id in self.returns_due.pop(day, []):
            line = SaleLine.objects.filter(sale_id=sale_id).select_related("product").order_by("line_no").first()
            allocations = list(line.allocations.select_related("batch").order_by("id"))
            expired = any(a.batch.expiry_date and a.batch.expiry_date < date for a in allocations)
            restock = line.product.restock_returns and not expired
            disposition = "RESTOCK" if restock else "DISPOSE"
            returns.create_return(
                self.store.manager, sale_id,
                lines=[{
                    "sale_line_id": line.id, "qty": str(min(line.qty, Decimal("1"))),
                    "disposition": disposition, "intact": disposition == "RESTOCK",
                }],
                reason="Not wanted" if disposition == "RESTOCK" else "Quality problem",
                refund_method="CASH", idempotency_key=self.key("return"),
            )

    # Stock losses and counts

    def _write_off(self, batch, quantity, reason, notes):
        inventory.record_wastage(
            self.store.manager, batch_id=batch.id, qty=str(quantity), reason_code=reason, notes=notes,
            idempotency_key=self.key("waste"),
        )

    def _dispose_expired(self, date):
        expired = Batch.objects.filter(qty_remaining__gt=0, expiry_date__lt=date).order_by("expiry_date", "id")
        for batch in expired:
            self._write_off(batch, batch.qty_remaining, "EXPIRED", "Past its expiry date")

    def _damage(self):
        for reason in ("DAMAGED", "SPOILED"):
            if not self.chance(0.25):
                continue
            i = int(self.event_rng.integers(len(self.store.items)))
            batch = Batch.objects.filter(product_id=self.ids[i], qty_remaining__gte=1).order_by("id").first()
            if batch:
                self._write_off(batch, 1, reason, "Found on the shelf")

    def _stocktake(self, day, date):
        discrepancy = self.scenarios.active("inventory_discrepancy") and day == self.scenarios.count_day
        names = list(self.store.categories)
        if discrepancy:
            scope = [self.store.items[i].category for i in self.scenarios.miscounted]
        elif day and day % STOCKTAKE_EVERY == 0 and day < self.scenarios.count_day - STOCKTAKE_EVERY // 2:
            scope = [names[(day // STOCKTAKE_EVERY) % len(names)]]
        else:
            return
        missing = {self.ids[i] for i in self.scenarios.miscounted} if discrepancy else set()
        for name in dict.fromkeys(scope):
            self._count_category(date, name, missing)

    def _count_category(self, date, name, missing):
        manager = self.store.manager
        category = self.store.categories[name]
        if not Batch.objects.filter(product__category=category, qty_remaining__gt=0).exists():
            return
        session = stocktake.start(manager, f"{name} count {date}", category.id)
        counts, differences, short = {}, [], set()
        for line in session.lines.select_related("batch").order_by("id"):
            counted = line.batch.qty_remaining
            # A quarter of the batch (at least one unit) is not on the shelf.
            if line.product_id in missing and line.product_id not in short and counted >= 1:
                short.add(line.product_id)
                counted -= max(Decimal("1"), Decimal(int(counted / 4)))
                differences.append(line.id)
            counts[line.id] = str(counted)
        stocktake.count(self.store.stock, session.id, counts)
        stocktake.submit(self.store.stock, session.id)
        if differences:
            stocktake.decide(manager, session.id, {
                line_id: ("ACCEPT", "Units not found on the shelf") for line_id in differences
            })
        stocktake.approve(manager, session.id)

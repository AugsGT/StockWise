"""Daily figures per product, derived from the ledger, sales and audit history.

Every figure for day d uses only events dated d or earlier, so a later return or
sale never changes an earlier day.
"""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.catalog.models import Product
from apps.core import clock
from apps.core.models import Setting
from apps.core.values import money
from apps.forecasting.models import DailyProductStat, ModelRun
from apps.inventory.models import Batch, StockMovement
from apps.sales.models import Sale, SaleLine, SaleReturnLine

ZERO = Decimal("0")


def data_source():
    """STORE, unless demonstration data was loaded (then SYNTHETIC, permanently)."""
    row = Setting.objects.filter(key="data_source").first()
    return row.value if row else ModelRun.STORE


def _local_date(moment):
    return timezone.localtime(moment).date()


def _active_days(product_ids):
    """{product_id: [(moment, status)]} from the audit history."""
    history = defaultdict(list)
    events = AuditEvent.objects.filter(
        action="product.status_changed", entity_id__in=product_ids
    ).order_by("occurred_at", "id")
    for event in events:
        history[event.entity_id].append((_local_date(event.occurred_at), event.after["status"]))
    return history


def _was_active(history, day):
    """True if the product was active at any moment of the day. New products start inactive."""
    status = Product.INACTIVE
    for changed_on, new_status in history:
        if changed_on < day:
            status = new_status
        elif changed_on == day and new_status == Product.ACTIVE:
            return True
    return status == Product.ACTIVE


def _stock_history(product_ids, start, end):
    """{(product_id, day): (opening, closing, ran_out)} of sellable stock."""
    batches = {
        batch.id: batch
        for batch in Batch.objects.filter(product_id__in=product_ids)
        .only("id", "product_id", "expiry_date", "parent_batch_id")
    }
    events = defaultdict(list)  # product_id -> [(moment, order, day, batch_id, quantity, held)]
    movements = StockMovement.objects.filter(product_id__in=product_ids, business_date__lte=end).values_list(
        "product_id", "occurred_at", "id", "business_date", "batch_id", "quantity"
    )
    for product_id, moment, movement_id, day, batch_id, quantity in movements:
        events[product_id].append((moment, movement_id, day, batch_id, quantity, None))
    holds = AuditEvent.objects.filter(
        action__in=["batch.quarantined", "batch.released"], entity_id__in=list(batches)
    )
    for event in holds:
        day = _local_date(event.occurred_at)
        if day <= end:
            held = event.action == "batch.quarantined"
            events[batches[event.entity_id].product_id].append(
                (event.occurred_at, event.id, day, event.entity_id, ZERO, held)
            )

    result = {}
    for product_id, rows in events.items():
        rows.sort(key=lambda row: (row[0], row[1]))
        balance = defaultdict(Decimal)
        # Batches split off by a return start in quarantine.
        held = {batch_id for batch_id, batch in batches.items() if batch.parent_batch_id}
        stocked = set()
        position = 0

        def apply(row):
            _, _, _, batch_id, quantity, hold = row
            balance[batch_id] += quantity
            if balance[batch_id] > 0:
                stocked.add(batch_id)
            else:
                stocked.discard(batch_id)
            if hold is True:
                held.add(batch_id)
            elif hold is False:
                held.discard(batch_id)

        def sellable(day):
            return sum(
                (
                    balance[b] for b in stocked
                    if b not in held and (batches[b].expiry_date is None or batches[b].expiry_date >= day)
                ),
                ZERO,
            )

        day = min(row[2] for row in rows)
        while day <= end:
            while position < len(rows) and rows[position][2] < day:
                apply(rows[position])
                position += 1
            opening = sellable(day)
            ran_out = opening <= 0
            while position < len(rows) and rows[position][2] == day:
                apply(rows[position])
                position += 1
                ran_out = ran_out or sellable(day) <= 0
            if day >= start:
                result[(product_id, day)] = (opening, sellable(day), ran_out)
            day += timedelta(days=1)
    return result


def compute(product_ids=None, start=None, end=None):
    """Unsaved DailyProductStat rows from each product's first stocked day to `end`."""
    end = end or clock.today()
    if product_ids is None:
        product_ids = list(Product.objects.values_list("id", flat=True))
    first = StockMovement.objects.order_by("business_date").values_list("business_date", flat=True).first()
    if first is None:
        return []
    start = max(start, first) if start else first

    sold = defaultdict(lambda: [ZERO, ZERO, ZERO])  # units, revenue, discounted units
    lines = SaleLine.objects.filter(
        product_id__in=product_ids, sale__status=Sale.COMPLETED,
        sale__business_date__gte=start, sale__business_date__lte=end,
    ).values_list("product_id", "sale__business_date", "qty", "line_total", "discount")
    for product_id, day, quantity, total, discount in lines:
        figures = sold[(product_id, day)]
        figures[0] += quantity
        figures[1] += total
        figures[2] += quantity if discount > 0 else ZERO
    returned = defaultdict(lambda: [ZERO, ZERO])  # units, refunds
    returns = SaleReturnLine.objects.filter(
        allocation__sale_line__product_id__in=product_ids,
        sale_return__business_date__gte=start, sale_return__business_date__lte=end,
    ).values_list("allocation__sale_line__product_id", "sale_return__business_date", "qty", "refund_amount")
    for product_id, day, quantity, amount in returns:
        returned[(product_id, day)][0] += quantity
        returned[(product_id, day)][1] += amount

    history = _active_days(product_ids)
    source = data_source()
    rows = []
    for (product_id, day), (opening, closing, ran_out) in sorted(_stock_history(product_ids, start, end).items()):
        units, revenue, discounted = sold.get((product_id, day), (ZERO, ZERO, ZERO))
        back, refunds = returned.get((product_id, day), (ZERO, ZERO))
        if not (units or back or _was_active(history[product_id], day)):
            continue
        rows.append(DailyProductStat(
            date=day, product_id=product_id, units_sold=units, units_returned=back, revenue=revenue,
            refunds=refunds, discounted_units=discounted,
            avg_price=money(revenue / units) if units else None,
            opening_stock=opening, closing_stock=closing, was_out_of_stock=ran_out, data_source=source,
        ))
    return rows


@transaction.atomic
def rebuild(start=None):
    """Replaces the stored rows from `start` (or all). Safe to run again."""
    rows = compute(start=start)
    stored = DailyProductStat.objects.all()
    if start:
        stored = stored.filter(date__gte=start)
    stored.delete()
    DailyProductStat.objects.bulk_create(rows, batch_size=1000)
    return len(rows)

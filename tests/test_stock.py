"""Receiving, reversal, FEFO, wastage, adjustment, quarantine, expiry and stocktakes."""

from datetime import timedelta
from decimal import Decimal

import pytest

from apps.audit.models import AuditEvent
from apps.core import clock, config_values
from apps.core.errors import Conflict, PermissionDenied, ServiceError
from apps.expiry import services as expiry
from apps.expiry.models import ExpiryAlert
from apps.inventory import queries, services as inventory
from apps.inventory.models import Batch, GoodsReceipt, StockMovement, WastageRecord
from apps.procurement import receiving
from apps.stocktake import services as stocktake
from tests.conftest import days, key


def left(batch):
    batch.refresh_from_db()
    return batch.qty_remaining


def movements(batch):
    return list(batch.movements.order_by("id").values_list("movement_type", "quantity"))


def tomorrow():
    return clock.freeze(clock.now() + timedelta(days=1))


# ------------------------------------------------------------------ receiving
def test_receiving_creates_batches_through_the_ledger(shop):
    milk = shop.product()
    batch = shop.stocked(milk, 12, cost="1.25")
    assert left(batch) == 12 and batch.unit_cost == Decimal("1.25")
    assert movements(batch) == [("RECEIPT", 12)]
    assert queries.reconcile() == []


def test_a_retried_receipt_posts_once_and_a_reused_key_conflicts(shop):
    milk = shop.product()
    line = shop.line(milk, 5, batch="B1")
    first = shop.receive(line, idempotency_key="r1", ref="DN-1")
    again = shop.receive(line, idempotency_key="r1", ref="DN-1")
    assert first.id == again.id and Batch.objects.count() == 1
    with pytest.raises(Conflict) as error:
        shop.receive(shop.line(milk, 6, batch="B1"), idempotency_key="r1", ref="DN-1")
    assert error.value.code == "IDEMPOTENCY_CONFLICT"


def test_a_delivery_reference_is_received_once_per_supplier(shop):
    milk = shop.product()
    shop.receive(shop.line(milk, 5), ref="dn-7")
    with pytest.raises(Conflict) as error:
        shop.receive(shop.line(milk, 5), ref=" DN-7 ")
    assert error.value.code == "DUPLICATE_RECEIPT"


@pytest.mark.parametrize("change", [
    {"qty": "0"}, {"qty": "-1"}, {"qty": "1.5"}, {"qty": "abc"}, {"unit_cost": "-1"},
    {"batch_number": ""}, {"expiry_date": ""}, {"expiry_date": "2000-01-01"},
    {"mfg_date": "2999-01-01"}, {"surprise": "x"},
])
def test_invalid_receipt_lines_change_nothing(shop, change):
    milk = shop.product()
    with pytest.raises(ServiceError):
        shop.receive({**shop.line(milk, 5), **change})
    assert Batch.objects.count() == 0 and GoodsReceipt.objects.count() == 0


def test_one_bad_line_rejects_the_whole_receipt(shop):
    milk = shop.product()
    with pytest.raises(ServiceError):
        shop.receive(shop.line(milk, 5), shop.line(milk, 5, expiry=-1))
    assert Batch.objects.count() == 0 and StockMovement.objects.count() == 0


def test_receiving_without_an_order_and_short_dated_goods_need_a_manager(shop):
    milk = shop.product(min_shelf_life_days=10)
    with pytest.raises(PermissionDenied) as error:
        shop.receive(shop.line(milk, 5), actor=shop.stock)
    assert error.value.code == "APPROVAL_REQUIRED"
    with pytest.raises(PermissionDenied):
        shop.receive(shop.line(milk, 5), actor=shop.cashier)
    shop.receive(shop.line(milk, 5, expiry=3))  # the manager may
    assert AuditEvent.objects.filter(action="receipt.override").exists()


# ------------------------------------------------------------------ reversal
def test_an_untouched_receipt_can_be_reversed_once(shop):
    milk = shop.product()
    receipt = shop.receive(shop.line(milk, 5), ref="DN-9")
    batch = receipt.lines.get().batch
    receiving.reverse_receipt(shop.manager, receipt.id, "Entered twice")
    assert left(batch) == 0
    assert movements(batch) == [("RECEIPT", 5), ("RECEIPT_REVERSAL", -5)]
    with pytest.raises(Conflict):
        receiving.reverse_receipt(shop.manager, receipt.id, "Again")
    with pytest.raises(Conflict):
        inventory.adjust_stock(shop.manager, batch_id=batch.id, qty="1", reason="x", idempotency_key=key())
    shop.receive(shop.line(milk, 5), ref="DN-9")  # the reference is free again


def test_reversal_is_refused_after_a_sale_even_if_the_sale_was_cancelled(shop):
    """The balance is back to the received quantity, but the stock has moved since."""
    from apps.sales import services as sales

    milk = shop.product()
    receipt = shop.receive(shop.line(milk, 5))
    batch = receipt.lines.get().batch
    sale = shop.sell(milk, 2)
    sales.cancel_sale(shop.manager, sale.id, "Mistake")
    assert left(batch) == 5
    with pytest.raises(Conflict) as error:
        receiving.reverse_receipt(shop.manager, receipt.id, "Wrong")
    assert error.value.code == "RECEIPT_ALREADY_CONSUMED"
    assert AuditEvent.objects.filter(action="receipt.reversal_rejected").exists()


def test_reversal_is_refused_after_offsetting_adjustments(shop):
    milk = shop.product()
    receipt = shop.receive(shop.line(milk, 5))
    batch = receipt.lines.get().batch
    for quantity in ["-1", "1"]:
        inventory.adjust_stock(shop.manager, batch_id=batch.id, qty=quantity, reason="x", idempotency_key=key())
    with pytest.raises(Conflict):
        receiving.reverse_receipt(shop.manager, receipt.id, "Wrong")


def test_reversal_needs_permission_and_a_reason(shop):
    receipt = shop.receive(shop.line(shop.product(), 5))
    with pytest.raises(PermissionDenied):
        receiving.reverse_receipt(shop.stock, receipt.id, "x")
    with pytest.raises(ServiceError):
        receiving.reverse_receipt(shop.manager, receipt.id, "  ")


# ------------------------------------------------------------------ FEFO
def test_sales_take_the_earliest_expiry_first_and_skip_unsellable_stock(shop):
    milk = shop.product()
    late = shop.stocked(milk, 5, expiry=30)
    early = shop.stocked(milk, 3, expiry=5)
    held = shop.stocked(milk, 4, expiry=2)
    inventory.set_hold_status(shop.manager, held.id, Batch.QUARANTINED, "Damaged box")
    today = shop.stocked(milk, 1, expiry=0)  # sellable on its expiry date
    sale = shop.sell(milk, 6)
    taken = [(a.batch_id, a.qty) for a in sale.lines.get().allocations.order_by("id")]
    assert taken == [(today.id, 1), (early.id, 3), (late.id, 2)]
    assert left(held) == 4
    with pytest.raises(Conflict) as error:
        shop.sell(milk, 4)
    assert error.value.code == "INSUFFICIENT_STOCK" and Decimal(error.value.details["available"]) == 3


def test_expired_stock_is_never_sold(shop):
    milk = shop.product()
    batch = shop.stocked(milk, 5, expiry=0)
    with tomorrow():
        with pytest.raises(Conflict):
            shop.sell(milk, 1)
        assert queries.stock_rows([milk])[0]["expired"] == 5
    assert left(batch) == 5


# ------------------------------------------------------------------ wastage, adjustment, quarantine
def test_wastage_limit_expiry_rule_and_retry(shop):
    milk = shop.product()
    batch = shop.stocked(milk, 50, cost="2.00")
    config_values.set_value(shop.admin, "wastage_approval_limit", "5")

    def waste(actor, qty, reason="DAMAGED", idempotency_key=None):
        return inventory.record_wastage(
            actor, batch_id=batch.id, qty=qty, reason_code=reason, idempotency_key=idempotency_key or key()
        )

    first = waste(shop.stock, "2", idempotency_key="w1")
    assert waste(shop.stock, "2", idempotency_key="w1").id == first.id and left(batch) == 48
    with pytest.raises(PermissionDenied) as error:
        waste(shop.stock, "3")
    assert error.value.code == "APPROVAL_REQUIRED"
    waste(shop.manager, "3")
    with pytest.raises(ServiceError):
        waste(shop.manager, "1", reason="EXPIRED")  # not expired yet
    with pytest.raises(Conflict):
        waste(shop.manager, "100")
    with pytest.raises(PermissionDenied):
        waste(shop.cashier, "1")
    assert left(batch) == 45 and WastageRecord.objects.count() == 2


def test_adjustment_cannot_go_below_zero(shop):
    batch = shop.stocked(shop.product(), 5)
    with pytest.raises(Conflict):
        inventory.adjust_stock(shop.manager, batch_id=batch.id, qty="-6", reason="x", idempotency_key=key())
    with pytest.raises(ServiceError):
        inventory.adjust_stock(shop.manager, batch_id=batch.id, qty="0", reason="x", idempotency_key=key())
    with pytest.raises(PermissionDenied):
        inventory.adjust_stock(shop.stock, batch_id=batch.id, qty="-1", reason="x", idempotency_key=key())
    assert left(batch) == 5


def test_quarantine_and_release_rights(shop):
    milk = shop.product()
    batch = shop.stocked(milk, 5)
    inventory.set_hold_status(shop.stock, batch.id, Batch.QUARANTINED, "Check")
    with pytest.raises(PermissionDenied):
        inventory.set_hold_status(shop.stock, batch.id, Batch.AVAILABLE, "Fine")
    inventory.set_hold_status(shop.manager, batch.id, Batch.AVAILABLE, "Fine")
    shop.sell(milk, 1)


# ------------------------------------------------------------------ expiry alerts
def test_expiry_check_raises_alerts_once_and_changes_no_stock(shop):
    milk = shop.product()
    soon = shop.stocked(milk, 5, expiry=3)
    shop.stocked(milk, 5, expiry=300)
    count = StockMovement.objects.count()
    assert expiry.run_check()["new_alerts"] == 1
    assert expiry.run_check()["new_alerts"] == 0
    assert StockMovement.objects.count() == count
    alert = ExpiryAlert.objects.get(batch=soon, status="OPEN")
    expiry.decide(shop.manager, alert.id, ExpiryAlert.DECISIONS[0], "Seen")
    with pytest.raises(Conflict):
        expiry.decide(shop.manager, alert.id, ExpiryAlert.DECISIONS[0])


def test_a_more_urgent_alert_replaces_the_earlier_one(shop):
    batch = shop.stocked(shop.product(), 5, expiry=3)
    expiry.run_check()
    with clock.freeze(clock.now() + timedelta(days=4)):
        expiry.run_check()
    open_alerts = ExpiryAlert.objects.filter(batch=batch, status="OPEN")
    assert [a.threshold_days for a in open_alerts] == [0]


# ------------------------------------------------------------------ stocktake
def started(shop, quantity=10):
    milk = shop.product()
    batch = shop.stocked(milk, quantity)
    session = stocktake.start(shop.manager, "Count")
    return milk, batch, session, session.lines.get()


def test_stocktake_applies_the_difference_found_at_count_time(shop):
    milk, batch, session, line = started(shop)
    stocktake.count(shop.stock, session.id, {line.id: "8"})
    shop.sell(milk, 3)  # sold after counting; must not be undone by the count
    stocktake.submit(shop.stock, session.id)
    with pytest.raises(Conflict):
        stocktake.approve(shop.manager, session.id)  # difference not yet decided
    with pytest.raises(ServiceError):
        stocktake.decide(shop.manager, session.id, {line.id: ("ACCEPT", "")})
    stocktake.decide(shop.manager, session.id, {line.id: ("ACCEPT", "Two missing")})
    assert left(batch) == 7
    stocktake.approve(shop.manager, session.id)
    assert left(batch) == 5
    with pytest.raises(Conflict):
        stocktake.approve(shop.manager, session.id)
    assert queries.reconcile() == []


def test_rejected_differences_change_nothing(shop):
    _, batch, session, line = started(shop)
    stocktake.count(shop.stock, session.id, {line.id: "1"})
    stocktake.submit(shop.stock, session.id)
    stocktake.decide(shop.manager, session.id, {line.id: ("REJECT", "Miscounted")})
    stocktake.approve(shop.manager, session.id)
    assert left(batch) == 10


def test_a_difference_that_would_go_negative_is_sent_back_for_recount(shop):
    milk, batch, session, line = started(shop)
    stocktake.count(shop.stock, session.id, {line.id: "2"})
    shop.sell(milk, 9)
    stocktake.submit(shop.stock, session.id)
    stocktake.decide(shop.manager, session.id, {line.id: ("ACCEPT", "Short")})
    _, short = stocktake.approve(shop.manager, session.id)
    assert [x.id for x in short] == [line.id] and left(batch) == 1
    stocktake.count(shop.stock, session.id, {line.id: "1"})
    line.refresh_from_db()
    assert line.variance == 0


def test_found_stock_becomes_a_batch_on_approval(shop):
    milk, batch, session, line = started(shop)
    stocktake.count(shop.stock, session.id, {line.id: "10"})
    found = stocktake.add_found_batch(
        shop.stock, session.id, product_id=milk.id, batch_number="SHELF", qty="4", expiry_date=str(days(9))
    )
    stocktake.submit(shop.stock, session.id)
    stocktake.decide(shop.manager, session.id, {found.id: ("ACCEPT", "Not booked in")})
    stocktake.approve(shop.manager, session.id)
    assert Batch.objects.get(batch_number="SHELF").qty_remaining == 4


def test_stocktake_rules(shop):
    milk, batch, session, line = started(shop)
    with pytest.raises(Conflict):
        stocktake.start(shop.manager, "Overlap")
    with pytest.raises(ServiceError):
        stocktake.submit(shop.stock, session.id)  # nothing counted
    with pytest.raises(ServiceError):
        stocktake.count(shop.stock, session.id, {line.id: "-1"})
    with pytest.raises(PermissionDenied):
        stocktake.approve(shop.stock, session.id)
    receipt = GoodsReceipt.objects.get()
    with pytest.raises(Conflict):
        receiving.reverse_receipt(shop.manager, receipt.id, "x")
    stocktake.cancel(shop.manager, session.id)
    with pytest.raises(Conflict):
        stocktake.count(shop.stock, session.id, {line.id: "1"})
    receiving.reverse_receipt(shop.manager, receipt.id, "x")

"""Requests arriving at the same moment, each on its own database connection."""

import threading

from django.db import connection

from apps.assistant import proposals
from apps.core.errors import ServiceError
from apps.inventory import queries, services as inventory
from apps.inventory.models import Batch, GoodsReceipt
from apps.procurement import receiving, replenishment
from apps.procurement.models import PurchaseOrder
from apps.sales import returns
from apps.sales.models import Sale, SaleReturn
from tests.conftest import key


def together(*actions):
    """Runs the actions simultaneously. Returns (results, expected refusals).
    Any other error, a deadlock included, fails the test."""
    barrier = threading.Barrier(len(actions))
    results, refused, crashed = [], [], []

    def work(action):
        try:
            barrier.wait(timeout=20)
            results.append(action())
        except ServiceError as error:
            refused.append(error.code)
        except Exception as error:
            crashed.append(repr(error))
        finally:
            connection.close()

    threads = [threading.Thread(target=work, args=[action]) for action in actions]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads), "a request is stuck"
    assert not crashed, crashed
    return results, refused


def left(batch):
    batch.refresh_from_db()
    return batch.qty_remaining


def test_stock_is_never_oversold(live_shop):
    milk = live_shop.product()
    batch = live_shop.stocked(milk, 10)
    results, refused = together(*[lambda: live_shop.sell(milk, 3) for _ in range(8)])
    assert len(results) == 3 and refused == ["INSUFFICIENT_STOCK"] * 5
    assert left(batch) == 1 and queries.reconcile() == []


def test_carts_in_opposite_order_do_not_deadlock(live_shop):
    from apps.sales import services as sales

    first, second = live_shop.product("AAA"), live_shop.product("BBB")
    live_shop.stocked(first, 100)
    live_shop.stocked(second, 100)

    def cart(products):
        return lambda: sales.checkout(
            live_shop.cashier, lines=[{"product_id": p.id, "qty": "1"} for p in products],
            payments=[{"method": "CASH", "amount": "100"}], idempotency_key=key(),
        )

    actions = [cart([first, second] if n % 2 else [second, first]) for n in range(10)]
    results, refused = together(*actions)
    assert len(results) == 10 and not refused and queries.reconcile() == []


def test_duplicate_submissions_make_one_sale(live_shop):
    milk = live_shop.product()
    batch = live_shop.stocked(milk, 10)
    results, refused = together(
        *[lambda: live_shop.sell(milk, 2, idempotency_key="double-click") for _ in range(6)]
    )
    assert len({sale.id for sale in results}) == 1 and len(results) == 6 and not refused
    assert Sale.objects.count() == 1 and left(batch) == 8


def test_simultaneous_returns_cannot_exceed_the_sale(live_shop):
    milk = live_shop.product()
    live_shop.stocked(milk, 10)
    sale = live_shop.sell(milk, 3)
    line = sale.lines.get()

    def give_back():
        return returns.create_return(
            live_shop.manager, sale.id, reason="x", refund_method="CASH", idempotency_key=key(),
            lines=[{"sale_line_id": line.id, "qty": "2", "disposition": "DISPOSE"}],
        )

    results, refused = together(*[give_back for _ in range(5)])
    assert len(results) == 1 and refused == ["RETURN_EXCEEDS_SOLD"] * 4
    assert SaleReturn.objects.count() == 1


def test_reversal_and_sale_cannot_both_happen(live_shop):
    milk = live_shop.product()
    for _ in range(5):
        receipt = live_shop.receive(live_shop.line(milk, 2))
        batch = receipt.lines.get().batch
        results, refused = together(
            lambda: receiving.reverse_receipt(live_shop.manager, receipt.id, "wrong"),
            lambda: live_shop.sell(milk, 2),
        )
        assert len(results) == 1 and len(refused) == 1
        assert left(batch) == 0 and queries.reconcile() == []


def test_reversal_and_wastage_cannot_both_happen(live_shop):
    milk = live_shop.product()
    for _ in range(5):
        receipt = live_shop.receive(live_shop.line(milk, 2))
        batch = receipt.lines.get().batch
        results, refused = together(
            lambda: receiving.reverse_receipt(live_shop.manager, receipt.id, "wrong"),
            lambda: inventory.record_wastage(
                live_shop.manager, batch_id=batch.id, qty="1", reason_code="DAMAGED", idempotency_key=key()
            ),
        )
        assert len(results) == 1 and len(refused) == 1
        assert queries.reconcile() == []


def test_one_delivery_is_received_once(live_shop):
    milk = live_shop.product()
    results, refused = together(
        *[lambda: live_shop.receive(live_shop.line(milk, 5), ref="DN-1") for _ in range(5)]
    )
    assert len(results) == 1 and refused == ["DUPLICATE_RECEIPT"] * 4
    assert GoodsReceipt.objects.count() == 1 and Batch.objects.count() == 1


def test_confirming_a_proposal_twice_makes_one_order(live_shop):
    milk = live_shop.product()
    action, _, _ = proposals.propose(
        live_shop.manager, live_shop.supplier.id, [{"product_id": milk.id, "quantity": "5"}]
    )
    results, refused = together(*[lambda: proposals.confirm(live_shop.manager, action.id) for _ in range(4)])
    assert len({order.id for order in results}) == 1 and not refused
    assert PurchaseOrder.objects.count() == 1


def test_two_replenishment_runs_do_not_draft_the_same_product_twice(live_shop):
    milk = live_shop.product(safety_stock="10")
    runs = [replenishment.run(live_shop.manager, key()) for _ in range(2)]

    def draft(run):
        row = run.recommendations.get()
        return lambda: replenishment.create_drafts(live_shop.manager, run.id, {row.id: "10"})

    results, refused = together(*[draft(run) for run in runs])
    assert not refused and PurchaseOrder.objects.filter(lines__product=milk).count() == 1

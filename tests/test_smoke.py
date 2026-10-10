from datetime import timedelta
from decimal import Decimal

from django.db import connection

from apps.analytics import queries as analytics
from apps.core import clock
from apps.expiry import services as expiry
from apps.forecasting import stats
from apps.inventory import queries as stock
from apps.inventory import services as inventory
from apps.procurement import queries as procurement_queries
from apps.procurement import receiving, replenishment, services as orders
from apps.sales import returns, services as sales
from apps.stocktake import services as stocktake
from tests.conftest import days, key


def check_deferred():
    """Runs the commit-time database checks now."""
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")


def test_full_service_walkthrough(shop):
    milk = shop.product(restock_returns=True, reorder_point="20", safety_stock="2")
    early = shop.stocked(milk, 4, expiry=3)
    late = shop.stocked(milk, 10, expiry=30)
    sale = shop.sell(milk, 6)
    check_deferred()
    assert [(a.batch_id, a.qty) for a in sale.lines.get().allocations.all()] == [(early.id, 4), (late.id, 2)]
    returns.create_return(
        shop.manager, sale.id, reason="unwanted", refund_method="CASH", idempotency_key=key(),
        lines=[{"sale_line_id": sale.lines.get().id, "qty": "1", "disposition": "RESTOCK", "intact": True},
               {"sale_line_id": sale.lines.get().id, "qty": "1", "disposition": "QUARANTINE"},
               {"sale_line_id": sale.lines.get().id, "qty": "1", "disposition": "DISPOSE"}],
    )
    check_deferred()
    second = shop.sell(milk, 1)
    sales.cancel_sale(shop.manager, second.id, "mistake")
    check_deferred()
    inventory.adjust_stock(shop.manager, batch_id=late.id, qty="-1", reason="count", idempotency_key=key())
    inventory.record_wastage(shop.manager, batch_id=late.id, qty="1", reason_code="DAMAGED", idempotency_key=key())
    inventory.set_hold_status(shop.stock, late.id, "QUARANTINED", "check seal")
    inventory.set_hold_status(shop.manager, late.id, "AVAILABLE", "fine")
    check_deferred()

    session = stocktake.start(shop.manager, "Weekly")
    line = session.lines.get(batch=late)
    stocktake.count(shop.stock, session.id, {line.id: "3"})
    stocktake.add_found_batch(
        shop.stock, session.id, product_id=milk.id, batch_number="FOUND", qty="2", expiry_date=str(days(9))
    )
    stocktake.submit(shop.stock, session.id)
    found = session.lines.get(found=True)
    stocktake.decide(shop.manager, session.id, {line.id: ("ACCEPT", "lost"), found.id: ("ACCEPT", "unlisted")})
    check_deferred()
    stocktake.approve(shop.manager, session.id)
    check_deferred()
    late.refresh_from_db()
    assert late.qty_remaining == 3
    assert stock.reconcile() == []

    assert expiry.run_check()["new_alerts"] >= 1
    assert expiry.run_check()["new_alerts"] == 0

    run = replenishment.run(shop.manager, key())
    row = run.recommendations.get()
    created, skipped = replenishment.create_drafts(shop.manager, run.id, {row.id: "12"})
    assert len(created) == 1 and not skipped
    assert replenishment.create_drafts(shop.manager, run.id, {row.id: "12"}) == ([], [milk.name])
    order = created[0]
    order = orders.approve(shop.manager, order.id, order.version)
    orders.mark_submitted(shop.manager, order.id, str(days(2)))
    po_line = order.lines.get()
    first = shop.receive(
        shop.line(milk, 5, po_line_id=po_line.id), kind="PO", actor=shop.stock, purchase_order_id=order.id
    )
    check_deferred()
    order.refresh_from_db()
    assert order.status == "PARTIALLY_RECEIVED"
    receiving.reverse_receipt(shop.manager, first.id, "wrong delivery")
    check_deferred()
    order.refresh_from_db()
    assert order.status == "SUBMITTED"
    shop.receive(
        shop.line(milk, 12, po_line_id=po_line.id), kind="PO", actor=shop.stock, purchase_order_id=order.id
    )
    check_deferred()
    orders.close(shop.manager, order.id)

    assert stats.rebuild() >= 1
    summary = analytics.sales_summary(clock.today() - timedelta(days=1), clock.today())
    assert summary[0]["sales_total"] == Decimal("13.20")
    assert summary[0]["refunds"] == Decimal("6.60")
    analytics.dashboard()
    analytics.velocity()
    analytics.valuation()
    analytics.stockouts(clock.today(), clock.today())
    analytics.wastage(clock.today(), clock.today())
    analytics.purchase_history(clock.today(), clock.today())
    analytics.forecast_accuracy()
    procurement_queries.supplier_metrics(shop.supplier.id)
    assert stock.reconcile() == []

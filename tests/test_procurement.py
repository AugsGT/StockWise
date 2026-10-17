"""Purchase orders, receiving against them and reordering."""

from decimal import Decimal

import pytest

from apps.audit.models import AuditEvent
from apps.core import config_values
from apps.core.errors import Conflict, PermissionDenied, ServiceError
from apps.procurement import receiving, replenishment
from apps.procurement import services as orders
from apps.procurement.calculations import replenishment as formula
from apps.procurement.models import PurchaseOrder
from apps.suppliers import services as suppliers
from tests.conftest import days, key


def order_for(shop, product, quantity="10", idempotency_key=None, actor=None):
    return orders.create_order(
        actor or shop.manager, supplier_id=shop.supplier.id, idempotency_key=idempotency_key or key("po"),
        lines=[{"product_id": product.id, "qty": quantity, "unit_cost": ""}],
    )


def sent(shop, product, quantity="10"):
    order = order_for(shop, product, quantity)
    order = orders.approve(shop.manager, order.id, order.version)
    return orders.mark_submitted(shop.manager, order.id, str(days(3)))


def deliver(shop, order, quantity, actor=None, cost="1.00"):
    line = order.lines.get()
    return receiving.post_receipt(actor or shop.stock, {
        "kind": "PO", "purchase_order_id": order.id, "supplier_ref": key("dn"),
        "lines": [{
            "po_line_id": line.id, "qty": str(quantity), "unit_cost": cost, "batch_number": key("lot"),
            "expiry_date": str(days(60)),
        }],
    }, key("receipt"))


def status(order):
    order.refresh_from_db()
    return order.status


def test_lifecycle_and_who_may_do_what(shop):
    milk = shop.product()
    order = order_for(shop, milk, idempotency_key="po-1")
    assert order_for(shop, milk, idempotency_key="po-1").id == order.id
    assert order.status == "DRAFT" and order.lines.get().unit_cost == Decimal("1.00")
    for actor in [shop.cashier, shop.stock]:
        with pytest.raises(PermissionDenied):
            order_for(shop, milk, actor=actor)
        with pytest.raises(PermissionDenied):
            orders.approve(actor, order.id, order.version)
    with pytest.raises(Conflict):
        orders.mark_submitted(shop.manager, order.id, str(days(3)))  # not approved
    with pytest.raises(Conflict) as error:
        orders.approve(shop.manager, order.id, order.version + 1)
    assert error.value.code == "STALE_VERSION"
    orders.approve(shop.manager, order.id, order.version)
    with pytest.raises(Conflict):
        orders.update_order(shop.manager, order.id, version=order.version + 1, lines=[
            {"product_id": milk.id, "qty": "999", "unit_cost": ""}
        ])
    with pytest.raises(ServiceError):
        orders.mark_submitted(shop.manager, order.id, str(days(-1)))
    orders.mark_submitted(shop.manager, order.id, str(days(3)))
    orders.confirm(shop.manager, order.id)
    assert status(order) == "CONFIRMED"
    assert AuditEvent.objects.filter(action="po.approved").count() == 1


def test_an_unapproved_order_cannot_be_received(shop):
    order = order_for(shop, shop.product())
    with pytest.raises(Conflict):
        deliver(shop, order, 5)


def test_partial_full_and_reversed_deliveries_update_the_order(shop):
    milk = shop.product()
    order = sent(shop, milk)
    deliver(shop, order, 4)
    assert status(order) == "PARTIALLY_RECEIVED" and order.lines.get().outstanding_qty == 6
    second = deliver(shop, order, 6)
    assert status(order) == "RECEIVED"
    receiving.reverse_receipt(shop.manager, second.id, "Wrong order")
    assert status(order) == "PARTIALLY_RECEIVED" and order.lines.get().received_qty == 4


def test_over_receipt_and_cost_difference(shop):
    order = sent(shop, shop.product())
    with pytest.raises(PermissionDenied) as error:
        deliver(shop, order, 11)
    assert error.value.code == "APPROVAL_REQUIRED"
    deliver(shop, order, 11, actor=shop.manager, cost="1.20")
    recorded = AuditEvent.objects.get(action="receipt.override").after
    assert {item[0] for item in recorded["overrides"]} == {"over_receipt", "cost_differs"}


def test_cancel_and_close(shop):
    milk = shop.product()
    order = sent(shop, milk)
    deliver(shop, order, 4)
    with pytest.raises(Conflict):
        orders.cancel(shop.manager, order.id, "x")
    with pytest.raises(ServiceError):
        orders.close(shop.manager, order.id)  # short, so a reason is required
    orders.close(shop.manager, order.id, "Supplier cannot send the rest")
    with pytest.raises(Conflict):
        deliver(shop, order, 6)
    other = order_for(shop, milk)
    orders.cancel(shop.manager, other.id, "Not needed")
    assert status(other) == "CANCELLED"


def test_order_line_rules(shop):
    milk = shop.product()
    off = shop.product("OFF", active=False)
    line = {"product_id": milk.id, "qty": "1", "unit_cost": ""}
    for lines in [[], [line, line], [{**line, "qty": "0"}], [{**line, "qty": "1.5"}],
                  [{**line, "unit_cost": "-1"}], [{**line, "product_id": off.id}]]:
        with pytest.raises(ServiceError):
            orders.create_order(shop.manager, supplier_id=shop.supplier.id, lines=lines, idempotency_key=key())
    assert PurchaseOrder.objects.count() == 0


# ------------------------------------------------------------------ reordering
@pytest.mark.parametrize("forecast, safety, available, outstanding, minimum, multiple, expected", [
    ("20", "5", "4", "0", "0", "1", ("21", "21")),
    ("20", "5", "30", "0", "0", "1", ("0", "0")),
    ("20", "5", "4", "21", "0", "1", ("0", "0")),
    ("20", "5", "4", "0", "0", "12", ("21", "24")),
    ("5", "0", "4", "0", "10", "6", ("1", "12")),
])
def test_replenishment_formula(forecast, safety, available, outstanding, minimum, multiple, expected):
    result = formula(*(Decimal(v) for v in (forecast, safety, available, outstanding, minimum, multiple)))
    assert result == tuple(Decimal(v) for v in expected)


def test_run_makes_drafts_once_and_never_approves(shop):
    config_values.set_value(shop.admin, "review_period_days", "7")
    milk = shop.product(safety_stock="20", reorder_point="10")
    suppliers.link_product(
        shop.manager, shop.supplier.id, milk.id, unit_cost="1.00", order_multiple="12", is_preferred=True
    )
    shop.stocked(milk, 3)
    run = replenishment.run(shop.manager, "run-1")
    assert replenishment.run(shop.manager, "run-1").id == run.id
    row = run.recommendations.get()
    assert row.suggested_qty == 24 and "insufficient_history" in row.flags
    created, skipped = replenishment.create_drafts(shop.manager, run.id, {row.id: "24"})
    assert [o.status for o in created] == ["DRAFT"] and not skipped
    created, skipped = replenishment.create_drafts(shop.manager, run.id, {row.id: "24"})
    assert created == [] and skipped == [milk.name]
    second = replenishment.run(shop.manager, "run-2")
    assert "on_open_draft" in second.recommendations.get().flags
    assert PurchaseOrder.objects.count() == 1


def test_outstanding_orders_reduce_the_suggestion(shop):
    milk = shop.product(safety_stock="20")
    assert replenishment.calculate()[0]["suggested_qty"] == 20
    sent(shop, milk, "15")
    row = replenishment.calculate()[0]
    assert (row["outstanding"], row["suggested_qty"]) == (15, 5)

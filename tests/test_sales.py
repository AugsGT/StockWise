"""Checkout, payments, cancellation, returns and refunds."""

from datetime import timedelta
from decimal import Decimal

import pytest

from apps.audit.models import AuditEvent
from apps.core import clock, config_values
from apps.core.errors import Conflict, PermissionDenied, ServiceError
from apps.inventory import queries
from apps.inventory.models import Batch, StockMovement, WastageRecord
from apps.sales import returns, services as sales
from apps.sales.models import Payment, Sale, SaleReturn
from tests.conftest import key


def left(batch):
    batch.refresh_from_db()
    return batch.qty_remaining


def checkout(shop, lines, payments, idempotency_key=None, actor=None):
    return sales.checkout(
        actor or shop.cashier, lines=lines, payments=payments, idempotency_key=idempotency_key or key("c")
    )


def cash(amount):
    return {"method": "CASH", "amount": amount}


def stocked(shop, quantity=10, **fields):
    milk = shop.product(price="2.20", **fields)
    return milk, shop.stocked(milk, quantity)


# ------------------------------------------------------------------ checkout
def test_totals_tax_payment_and_change(shop):
    milk, batch = stocked(shop)
    sale = checkout(shop, [{"product_id": milk.id, "qty": "3"}], [cash("10")])
    assert (sale.subtotal, sale.discount_total, sale.grand_total) == (
        Decimal("6.60"), Decimal("0.00"), Decimal("6.60")
    )
    assert sale.tax_total == Decimal("0.60")  # 10% included in the price
    assert sales.change_given(sale) == Decimal("3.40")
    assert sale.payments.get().amount == Decimal("6.60")
    assert left(batch) == 7 and sale.receipt_number.startswith("S-")


def test_split_payment_and_payment_rules(shop):
    milk, _ = stocked(shop)
    cart = [{"product_id": milk.id, "qty": "1"}]
    sale = checkout(shop, cart, [{"method": "CARD", "amount": "2.00", "reference": "1234"}, cash("1")])
    assert sorted(p.amount for p in sale.payments.all()) == [Decimal("0.20"), Decimal("2.00")]
    for payments in [[cash("2.19")], [], [{"method": "CARD", "amount": "3"}],
                     [{"method": "CHEQUE", "amount": "3"}], [cash("-3")],
                     [{"method": "CARD", "amount": "2.20"}, cash("5")]]:
        with pytest.raises(ServiceError):
            checkout(shop, cart, payments)
    assert Sale.objects.count() == 1


@pytest.mark.parametrize("lines", [
    [], [{"product_id": 999999, "qty": "1"}], [{"product_id": "x", "qty": "1"}],
    [{"qty": "1"}], [{"product_id": 1, "qty": "1", "unit_price": "0"}],
])
def test_invalid_carts(shop, lines):
    stocked(shop)
    with pytest.raises(ServiceError):
        checkout(shop, lines, [cash("100")])
    assert Sale.objects.count() == 0


@pytest.mark.parametrize("quantity", ["0", "-1", "0.5", "1e9", "NaN"])
def test_invalid_quantities(shop, quantity):
    milk, batch = stocked(shop)
    with pytest.raises(ServiceError):
        checkout(shop, [{"product_id": milk.id, "qty": quantity}], [cash("100")])
    assert left(batch) == 10


def test_a_failing_line_rolls_back_the_whole_sale_and_is_recorded(shop):
    milk, batch = stocked(shop)
    empty = shop.product("EGGS")
    with pytest.raises(Conflict) as error:
        checkout(shop, [{"product_id": milk.id, "qty": "1"}, {"product_id": empty.id, "qty": "1"}], [cash("100")])
    assert error.value.code == "INSUFFICIENT_STOCK"
    assert left(batch) == 10 and Sale.objects.count() == 0 and Payment.objects.count() == 0
    assert AuditEvent.objects.filter(action="sale.rejected_insufficient_stock").exists()


def test_the_same_product_twice_cannot_oversell(shop):
    milk, batch = stocked(shop, 3)
    cart = [{"product_id": milk.id, "qty": "2"}, {"product_id": milk.id, "qty": "2"}]
    with pytest.raises(Conflict):
        checkout(shop, cart, [cash("100")])
    assert left(batch) == 3


def test_a_retried_checkout_sells_once(shop):
    milk, batch = stocked(shop)
    cart = [{"product_id": milk.id, "qty": "2"}]
    first = checkout(shop, cart, [cash("5")], "same")
    second = checkout(shop, cart, [cash("5")], "same")
    assert first.id == second.id and left(batch) == 8
    for kwargs in [{"lines": [{"product_id": milk.id, "qty": "3"}]}, {"actor": shop.manager}]:
        with pytest.raises(Conflict) as error:
            checkout(shop, kwargs.get("lines", cart), [cash("5")], "same", kwargs.get("actor"))
        assert error.value.code == "IDEMPOTENCY_CONFLICT"
    with pytest.raises(ServiceError):
        sales.checkout(shop.cashier, lines=cart, payments=[cash("5")], idempotency_key="")


def test_price_change_discount_limit_and_inactive_products(shop):
    milk, _ = stocked(shop)
    with pytest.raises(Conflict) as error:
        checkout(shop, [{"product_id": milk.id, "qty": "1", "expected_price": "2.00"}], [cash("5")])
    assert error.value.code == "PRICE_CHANGED"
    discounted = [{"product_id": milk.id, "qty": "1", "discount": "1.00"}]
    with pytest.raises(PermissionDenied) as error:
        checkout(shop, discounted, [cash("5")])
    assert error.value.code == "APPROVAL_REQUIRED"
    sale = checkout(shop, discounted, [cash("5")], actor=shop.manager)
    assert sale.grand_total == Decimal("1.20")
    assert AuditEvent.objects.filter(action="sale.discount_authorized").exists()
    with pytest.raises(ServiceError):
        checkout(shop, [{"product_id": milk.id, "qty": "1", "discount": "9"}], [cash("5")], actor=shop.manager)
    inactive = shop.product("OFF", active=False)
    with pytest.raises(ServiceError):
        checkout(shop, [{"product_id": inactive.id, "qty": "1"}], [cash("5")])
    with pytest.raises(PermissionDenied):
        checkout(shop, [{"product_id": milk.id, "qty": "1"}], [cash("5")], actor=shop.stock)


def test_quote_saves_nothing(shop):
    milk, _ = stocked(shop)
    assert sales.quote(shop.cashier, [{"product_id": milk.id, "qty": "2"}])["grand_total"] == Decimal("4.40")
    assert Sale.objects.count() == 0


def test_weighed_products_use_three_decimals(shop):
    apples, batch = stocked(shop, unit=None)
    loose = shop.product("APPLE", price="3.00", unit=shop.kg)
    bin_ = shop.stocked(loose, "2.500")
    sale = checkout(shop, [{"product_id": loose.id, "qty": "0.335"}], [cash("5")])
    assert sale.grand_total == Decimal("1.01") and left(bin_) == Decimal("2.165")


# ------------------------------------------------------------------ cancellation
def test_cancellation_restores_stock_and_refunds_once(shop):
    milk, batch = stocked(shop)
    sale = shop.sell(milk, 4)
    with pytest.raises(PermissionDenied):
        sales.cancel_sale(shop.cashier, sale.id, "x")
    sales.cancel_sale(shop.manager, sale.id, "Wrong items")
    assert left(batch) == 10
    assert sale.payments.get(direction=Payment.REFUND).amount == sale.grand_total
    with pytest.raises(Conflict):
        sales.cancel_sale(shop.manager, sale.id, "Again")
    with pytest.raises(Conflict):
        refund(shop, sale, "1")
    assert queries.reconcile() == []


def test_yesterdays_sale_cannot_be_cancelled(shop):
    milk, _ = stocked(shop)
    sale = shop.sell(milk, 1)
    with clock.freeze(clock.now() + timedelta(days=1)):
        with pytest.raises(Conflict):
            sales.cancel_sale(shop.manager, sale.id, "Late")


# ------------------------------------------------------------------ returns
def refund(shop, sale, quantity, disposition="DISPOSE", actor=None, idempotency_key=None, **extra):
    line = {"sale_line_id": sale.lines.get().id, "qty": quantity, "disposition": disposition, **extra}
    return returns.create_return(
        actor or shop.manager, sale.id, lines=[line], reason="Customer return", refund_method="CASH",
        idempotency_key=idempotency_key or key("ret"),
    )


def test_partial_returns_never_exceed_what_was_sold_or_paid(shop):
    milk, _ = stocked(shop)
    sale = checkout(shop, [{"product_id": milk.id, "qty": "3", "discount": "0.01"}], [cash("10")],
                    actor=shop.manager)
    amounts = [refund(shop, sale, "1").refund_total for _ in range(3)]
    assert sum(amounts) == sale.grand_total
    with pytest.raises(Conflict) as error:
        refund(shop, sale, "1")
    assert error.value.code == "RETURN_EXCEEDS_SOLD"
    with pytest.raises(Conflict):
        sales.cancel_sale(shop.manager, sale.id, "x")


def test_a_retried_return_refunds_once(shop):
    milk, _ = stocked(shop)
    sale = shop.sell(milk, 3)
    first = refund(shop, sale, "1", idempotency_key="r")
    assert refund(shop, sale, "1", idempotency_key="r").id == first.id
    assert SaleReturn.objects.count() == 1
    assert Payment.objects.filter(direction=Payment.REFUND).count() == 1


def test_disposed_returns_become_wastage(shop):
    milk, batch = stocked(shop)
    sale = shop.sell(milk, 2)
    refund(shop, sale, "2")
    assert left(batch) == 8
    assert WastageRecord.objects.get().reason_code == "RETURN_DISPOSED"
    types = list(StockMovement.objects.filter(batch=batch).order_by("id").values_list("movement_type", flat=True))
    assert types == ["RECEIPT", "SALE", "RETURN", "WASTAGE"]


def test_restock_needs_permission_for_the_product_intact_and_unexpired(shop):
    milk, batch = stocked(shop)
    with pytest.raises(Conflict):
        refund(shop, shop.sell(milk, 1), "1", "RESTOCK", intact=True)
    sealed = shop.product("TIN", restock_returns=True)
    tin = shop.stocked(sealed, 5, expiry=2)
    sale = shop.sell(sealed, 2)
    with pytest.raises(ServiceError):
        refund(shop, sale, "1", "RESTOCK")
    refund(shop, sale, "1", "RESTOCK", intact=True)
    assert left(tin) == 4
    with clock.freeze(clock.now() + timedelta(days=3)):
        with pytest.raises(Conflict):
            refund(shop, sale, "1", "RESTOCK", intact=True)


def test_quarantined_returns_go_to_a_separate_held_batch(shop):
    milk, batch = stocked(shop)
    sale = shop.sell(milk, 2)
    refund(shop, sale, "2", "QUARANTINE")
    held = Batch.objects.get(parent_batch=batch)
    assert held.hold_status == Batch.QUARANTINED and held.qty_remaining == 2 and left(batch) == 8
    assert queries.reconcile() == []


def test_return_window_and_cashier_limit_need_a_manager(shop):
    milk, _ = stocked(shop)
    sale = shop.sell(milk, 3)
    with pytest.raises(PermissionDenied) as error:
        refund(shop, sale, "1", actor=shop.cashier)  # default cashier limit is 0
    assert error.value.code == "APPROVAL_REQUIRED"
    config_values.set_value(shop.admin, "cashier_return_limit", "100")
    refund(shop, sale, "1", actor=shop.cashier)
    window = config_values.get("return_window_days")
    with clock.freeze(clock.now() + timedelta(days=window + 1)):
        with pytest.raises(PermissionDenied):
            refund(shop, sale, "1", actor=shop.cashier)
        refund(shop, sale, "1")
    assert AuditEvent.objects.filter(action="return.override").exists()


def test_a_return_line_must_belong_to_the_sale(shop):
    milk, _ = stocked(shop)
    first, second = shop.sell(milk, 1), shop.sell(milk, 1)
    line = {"sale_line_id": second.lines.get().id, "qty": "1", "disposition": "DISPOSE"}
    with pytest.raises(ServiceError):
        returns.create_return(
            shop.manager, first.id, lines=[line], reason="x", refund_method="CASH", idempotency_key=key()
        )

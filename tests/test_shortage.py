"""The shortage investigation: its rules, the traps in the reorder figures, and its safety."""

from datetime import datetime, time, timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.assistant import chat, investigate
from apps.assistant.mcp_server import build_server
from apps.assistant.models import PendingAction
from apps.core import clock
from apps.core.errors import PermissionDenied
from apps.inventory import services as inventory
from apps.procurement import replenishment, shortage
from apps.procurement import services as orders
from apps.procurement.models import PurchaseOrder
from tests.conftest import days, key

HISTORY = 40


def at(days_ago, hour=12):
    return timezone.make_aware(datetime.combine(timezone.localdate() - timedelta(days=days_ago), time(hour)))


def selling(shop, sku="MILK", stocked=200, daily=4, recent=None, **fields):
    """A product received 40 days ago and sold every day since, up to yesterday.
    `recent` is the daily quantity of the last 14 days."""
    with clock.freeze(at(HISTORY, 7)):
        product = shop.product(sku, **fields)
        batch = shop.stocked(product, stocked, expiry=200)
    for ago in range(HISTORY - 1, 0, -1):
        quantity = recent if recent is not None and ago <= 14 else daily
        if quantity:
            with clock.freeze(at(ago)):
                shop.sell(product, quantity)
    return product, batch


def order_for(shop, product, qty="48", status="SUBMITTED", expected_ago=None, sent_ago=10):
    with clock.freeze(at(sent_ago)):
        order = orders.create_order(
            shop.manager, supplier_id=shop.supplier.id, idempotency_key=key(),
            lines=[{"product_id": product.id, "qty": qty, "unit_cost": ""}],
        )
        if status == "DRAFT":
            return order
        order = orders.approve(shop.manager, order.id, order.version)
        if status == "APPROVED":
            return order
        # A negative age is a date still to come.
        expected = timezone.localdate() - timedelta(days=-2 if expected_ago is None else expected_ago)
    # An expected date may not be in the past when the order is sent, so it is sent back then.
    with clock.freeze(at(sent_ago)):
        return orders.mark_submitted(shop.manager, order.id, str(expected))


def run(shop, product):
    return shortage.investigate(shop.manager, product.id)


def verdicts(result):
    return {finding["code"]: finding["verdict"] for finding in result["findings"]}


def fact(result, measure):
    return next(entry["value"] for entry in result["evidence"] if entry["measure"] == measure)


def test_low_with_nothing_on_order_suggests_the_formula_quantity(shop):
    # 200 received, 39 days at 4 = 156 sold, 44 left.
    product, _ = selling(shop, reorder_point="50", safety_stock="60")
    result = run(shop, product)
    assert result["premise"]["verdict"] == "LOW" and fact(result, "sellable_qty") == "44.000"
    found = verdicts(result)
    assert found["NO_ORDER_PLACED"] == "SUPPORTED" and found["DEMAND_UP"] == "CONTRADICTED"
    assert found["ORDER_OVERDUE"] == "CONTRADICTED" and found["STOCK_LOST"] == "CONTRADICTED"
    expected = replenishment.calculate(replenishment.Product.objects.filter(id=product.id))[0]
    advice = result["recommendation"]
    assert advice["status"] == "REORDER" and Decimal(advice["suggested_qty"]) == expected["suggested_qty"]


def test_every_finding_cites_evidence_that_exists(shop):
    product, _ = selling(shop, reorder_point="50")
    result = run(shop, product)
    known = {entry["id"] for entry in result["evidence"]}
    cited = {e for finding in result["findings"] for e in finding["evidence"]}
    assert cited | set(result["recommendation"]["evidence"]) <= known


def test_rising_demand(shop):
    product, _ = selling(shop, stocked=300, daily=3, recent=8, reorder_point="200")
    result = run(shop, product)
    assert verdicts(result)["DEMAND_UP"] == "SUPPORTED"
    # The 28-day average is well below the last week.
    assert verdicts(result)["DEMAND_ESTIMATE_LAGS"] == "SUPPORTED"


def test_a_product_with_plenty_of_stock_is_not_called_low(shop):
    product, _ = selling(shop, stocked=2000, reorder_point="10")
    result = run(shop, product)
    assert result["premise"]["verdict"] == "NOT_LOW"
    assert "STOCK_LOST" not in verdicts(result) and "NO_ORDER_PLACED" not in verdicts(result)
    advice = result["recommendation"]
    assert advice["status"] == "NO_ORDER_NEEDED" and advice["suggested_qty"] == "0.000"


def test_an_overdue_order_is_not_trusted_as_incoming(shop):
    product, _ = selling(shop, reorder_point="50", safety_stock="60")
    order = order_for(shop, product, qty="500", expected_ago=5)
    result = run(shop, product)
    assert verdicts(result)["ORDER_OVERDUE"] == "SUPPORTED"
    advice = result["recommendation"]
    assert advice["status"] == "CHECK_FIRST" and advice["suggested_qty"] == "0.000"
    assert Decimal(advice["alternative_qty"]) > 0 and order.number in advice["alternative_assumes"]


def test_an_approved_order_that_was_never_sent(shop):
    product, _ = selling(shop, reorder_point="50", safety_stock="60")
    order_for(shop, product, qty="500", status="APPROVED")
    result = run(shop, product)
    assert verdicts(result)["ORDER_NOT_SENT"] == "SUPPORTED"
    assert result["recommendation"]["status"] == "CHECK_FIRST"


def test_a_draft_that_already_holds_the_product(shop):
    product, _ = selling(shop, reorder_point="50", safety_stock="100")
    order_for(shop, product, qty="12", status="DRAFT")
    result = run(shop, product)
    assert verdicts(result)["NO_ORDER_PLACED"] == "CONTRADICTED"
    assert result["recommendation"]["status"] == "CHECK_FIRST"


def test_a_late_and_short_delivery(shop):
    product, _ = selling(shop, reorder_point="50")
    order = order_for(shop, product, qty="48", expected_ago=8)
    line = order.lines.get()
    with clock.freeze(at(3)):
        shop.receive(
            {"po_line_id": line.id, "qty": "20", "unit_cost": "1.00", "batch_number": "LATE",
             "expiry_date": str(days(100))},
            kind="PO", purchase_order_id=order.id,
        )
    found = verdicts(run(shop, product))
    assert found["LATE_DELIVERY"] == "SUPPORTED" and found["SHORT_DELIVERY"] == "SUPPORTED"


def test_lost_stock(shop):
    product, batch = selling(shop, reorder_point="50")
    with clock.freeze(at(2)):
        inventory.record_wastage(
            shop.manager, batch_id=batch.id, qty="20", reason_code="DAMAGED", idempotency_key=key()
        )
    assert verdicts(run(shop, product))["STOCK_LOST"] == "SUPPORTED"


def test_too_little_history_is_never_no_order_needed(shop):
    product = shop.product("NEW")
    shop.stocked(product, 30, expiry=100)
    result = run(shop, product)
    assert verdicts(result)["DEMAND_UP"] == "CANNOT_TELL"
    assert verdicts(result)["REORDER_POINT_LOW"] == "CANNOT_TELL"
    assert result["recommendation"]["status"] == "CANNOT_TELL"
    assert result["recommendation"]["suggested_qty"] is None


def test_without_a_supplier_no_quantity_is_given(shop):
    product, _ = selling(shop, sku="SOLO", reorder_point="50", link=False)
    assert run(shop, product)["recommendation"]["status"] == "CANNOT_TELL"


def test_an_inactive_product(shop):
    product = shop.product("OFF", active=False)
    result = run(shop, product)
    assert result["recommendation"]["status"] == "CANNOT_TELL" and result["findings"] == []


def test_it_writes_nothing(shop):
    product, _ = selling(shop, reorder_point="50")
    before = PurchaseOrder.objects.count()
    run(shop, product)
    assert PurchaseOrder.objects.count() == before


@pytest.mark.parametrize("who", ["cashier", "stock"])
def test_only_those_who_may_see_all_the_figures(shop, who):
    product = shop.product("MILK")
    with pytest.raises(PermissionDenied):
        shortage.investigate(getattr(shop, who), product.id)


# ------------------------------------------------------------------ chat, page and proposal
@pytest.mark.parametrize(("question", "name"), [
    ("Why is Fresh Milk running low, and should we reorder?", "Fresh Milk"),
    ("why are the bananas out of stock?", "bananas"),
    ("Why have we run out of Greek Yogurt?", "Greek Yogurt"),
    ("Why did we run out of Greek Yogurt?", "Greek Yogurt"),
    ("Should we reorder Cheddar?", "Cheddar"),
    ("Should I order more of the orange juice and bread?", "orange juice"),
    ("Investigate the shortage of MILK.", "MILK"),
])
def test_questions_about_one_product_are_recognised(question, name):
    assert investigate.product_text(question) == name


@pytest.mark.parametrize("question", [
    "What should I reorder?", "Which products are low on stock?", "Why did sales fall last week?",
    "Why are sales so low?", "Should we reorder it?", "Order some more milk.", "How much milk do we have?",
])
def test_other_questions_are_left_alone(question):
    assert investigate.product_text(question) is None


def test_chat_investigates_one_product_without_a_model(shop, settings):
    settings.ASSISTANT_PROVIDER = "offline"
    selling(shop, name="Fresh Milk", reorder_point="50", safety_stock="60")
    reply, used = chat.respond(shop.manager, "Why is Fresh Milk running low, and should we reorder?")
    assert [call["tool"] for call in used] == ["investigate_shortage"]
    assert "Nothing is on order" in reply and "Nothing has been created" in reply
    assert not PendingAction.objects.exists()


def test_chat_asks_which_product(shop, settings):
    settings.ASSISTANT_PROVIDER = "offline"
    shop.product("A", name="Fresh Milk")
    shop.product("B", name="Oat Milk")
    reply, used = chat.respond(shop.manager, "Why is milk running low?")
    assert used == [] and "Fresh Milk (A)" in reply and "Oat Milk (B)" in reply


def test_the_investigation_is_not_offered_to_a_language_model(shop):
    server = build_server(lambda: shop.manager, "assistant")
    assert "investigate_shortage" not in {tool["name"] for tool in chat._tools(server)}


def test_the_page_proposes_the_current_quantity_and_creates_nothing(shop, client):
    product, _ = selling(shop, reorder_point="50", safety_stock="60")
    client.force_login(shop.manager)
    url = reverse("product-shortage", args=[product.id])
    shown = client.get(url).content.decode()
    assert "Propose draft order" in shown and " style=" not in shown
    wanted = run(shop, product)["recommendation"]["suggested_qty"]
    assert client.post(url, {"quantity": "9999"}).status_code == 302
    action = PendingAction.objects.get()
    assert Decimal(action.arguments["lines"][0]["quantity"]) == Decimal(wanted)
    assert PurchaseOrder.objects.count() == 0


def test_the_page_refuses_to_propose_when_no_order_is_recommended(shop, client):
    product, _ = selling(shop, stocked=2000, reorder_point="10")
    client.force_login(shop.manager)
    url = reverse("product-shortage", args=[product.id])
    assert "Propose draft order" not in client.get(url).content.decode()
    client.post(url)
    assert not PendingAction.objects.exists()
    client.force_login(shop.cashier)
    assert client.get(url).status_code == 403

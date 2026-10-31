"""Purchasing and basket figures against values worked by hand."""

from datetime import date

import pytest

from apps.analytics import queries, service
from apps.core.errors import PermissionDenied, ServiceError
from apps.procurement import receiving
from apps.procurement import services as orders
from apps.sales import services as sales
from apps.suppliers import services as suppliers
from tests.analytics_helpers import TODAY, ago, on, value
from tests.conftest import key


def order(shop, supplier, product, qty, cost, approve=True):
    created = orders.create_order(
        shop.manager, supplier_id=supplier.id, idempotency_key=key("order"),
        lines=[{"product_id": product.id, "qty": str(qty), "unit_cost": cost}],
    )
    if approve:
        orders.approve(shop.manager, created.id, created.version)
    return created


def deliver(shop, placed, qty, cost):
    line = placed.lines.get()
    return shop.receive(
        shop.line(line.product, qty, cost=cost, po_line_id=line.id), kind="PO", purchase_order_id=placed.id,
        supplier_id=placed.supplier_id,
    )


@pytest.fixture
def buying(shop):
    """March to date: Fresh Co 49.00 and Dry Goods 21.50. February: 10.00. Outstanding: 62.50."""
    with on(date(2026, 1, 15)):
        shop.dry = suppliers.save_supplier(shop.manager, {"name": "Dry Goods", "default_lead_time_days": 5})
        shop.a = shop.product("A")
        shop.b = shop.product("B")
        shop.c = shop.product("C")
        shop.receive(shop.line(shop.a, 1, cost="1.00"))
    with on(date(2026, 2, 10)):
        shop.receive(shop.line(shop.a, 10, cost="1.00"))
    with on(ago(10)):
        shop.receive(shop.line(shop.a, 10, cost="1.20"), shop.line(shop.b, 4, cost="5.00"))
    with on(ago(8)):
        shop.receive(shop.line(shop.a, 10, cost="1.40"), supplier_id=shop.dry.id)
    with on(ago(7)):
        shop.receive(shop.line(shop.b, 100, cost="5.00"), kind="OPENING")
    with on(ago(6)):
        wrong = shop.receive(shop.line(shop.c, 5, cost="2.00"))
        receiving.reverse_receipt(shop.manager, wrong.id, "entered twice")
    with on(ago(4)):
        part = order(shop, shop.dry, shop.a, 20, "1.50")
        deliver(shop, part, 5, "1.50")
        order(shop, shop.supplier, shop.b, 10, "4.00")
        order(shop, shop.supplier, shop.c, 7, "9.00", approve=False)
    with on(ago(3)):
        short = order(shop, shop.supplier, shop.a, 10, "1.00")
        deliver(shop, short, 2, "1.00")
        orders.close(shop.manager, short.id, "rest cancelled")
        extra = order(shop, shop.supplier, shop.b, 2, "5.00")
        deliver(shop, extra, 3, "5.00")
    return shop


def bought(shop, **arguments):
    return service.procurement_report(shop.manager, **arguments)


def test_purchases_this_month_against_last(buying):
    with on(TODAY):
        result = bought(buying, compare="previous_period")
    total = result["totals"]["purchase_value"]
    assert (total["value"], total["previous"], total["change"], total["change_pct"]) == (
        "70.50", "10.00", "60.50", "605.00"
    )
    assert value(result, "receipts") == 5
    assert result["items"] == []
    assert any("purchase tax" in note for note in result["quality"]["notes"])


def test_purchases_by_supplier(buying):
    with on(TODAY):
        result = bought(buying, group_by="supplier")
        old = queries.purchase_history(date(2026, 3, 1), TODAY)
    assert [(r["supplier_name"], r["purchase_value"], r["receipts"], r["share_pct"]) for r in result["items"]] == [
        ("Fresh Co", "49.00", 3, "69.50"), ("Dry Goods", "21.50", 2, "30.50")
    ]
    assert "quantity" not in result["items"][0]  # a supplier's quantities have different units
    # The purchases report leaves out opening stock and reversed deliveries in the same way.
    assert {r["receipt__supplier__name"]: float(r["value"]) for r in old} == {"Fresh Co": 49.0, "Dry Goods": 21.5}


def test_unit_costs_and_their_change_by_product(buying):
    with on(TODAY):
        result = bought(
            buying, compare="previous_period", group_by="product", sort_by="avg_cost_change_pct"
        )
    first, second = result["items"]
    assert (first["name"], first["quantity"], first["avg_unit_cost"]) == ("Product A", "27.000", "1.3148")
    assert (first["previous_avg_unit_cost"], first["avg_cost_change_pct"]) == ("1.0000", "31.48")
    assert (second["name"], second["avg_unit_cost"], second["avg_cost_change_pct"]) == ("Product B", "5.0000", None)
    assert second["change_pct"] is None  # nothing was bought the month before


def test_supplier_and_product_and_one_product_by_month(buying):
    with on(TODAY):
        pairs = bought(buying, group_by="supplier_product")
        months = bought(
            buying, period="custom", from_date=date(2026, 1, 1), to_date=TODAY, group_by="month",
            product_ids=[buying.a.id],
        )
    assert len(pairs["items"]) == 3
    assert [(r["month_start"], r["purchase_value"], r["avg_unit_cost"]) for r in months["items"]] == [
        ("2026-01-01", "1.00", "1.0000"), ("2026-02-01", "10.00", "1.0000"), ("2026-03-01", "35.50", "1.3148")
    ]


def test_one_supplier(buying):
    with on(TODAY):
        result = bought(buying, supplier_id=buying.dry.id)
    assert value(result, "purchase_value") == "21.50"


def test_before_the_first_delivery(buying):
    with on(TODAY):
        result = bought(buying, period="custom", from_date=date(2025, 12, 1), to_date=date(2025, 12, 31))
    assert value(result, "purchase_value") is None
    assert result["quality"]["status"] == "not_recorded"


def test_outstanding_orders(buying):
    with on(TODAY):
        result = bought(buying, view="outstanding", group_by="supplier")
        products = bought(buying, view="outstanding", group_by="product", sort_by="quantity")
    assert (value(result, "outstanding_value"), value(result, "orders")) == ("62.50", 2)
    assert [(r["supplier_name"], r["outstanding_value"]) for r in result["items"]] == [
        ("Fresh Co", "40.00"), ("Dry Goods", "22.50")
    ]
    assert [(r["status"], r["outstanding_value"]) for r in result["by_status"]] == [
        ("APPROVED", "40.00"), ("PARTIALLY_RECEIVED", "22.50")
    ]
    assert [(r["name"], r["quantity"]) for r in products["items"]] == [
        ("Product A", "15.000"), ("Product B", "10.000")
    ]
    assert result["period"] is None


@pytest.mark.parametrize("arguments", [
    {"view": "paid"},
    {"group_by": "category"},
    {"sort_by": "value"},
    {"group_by": "supplier", "sort_by": "quantity"},
    {"group_by": "product", "sort_by": "avg_cost_change_pct"},
    {"view": "outstanding", "compare": "previous_period"},
    {"view": "outstanding", "group_by": "month"},
    {"supplier_id": "x"},
])
def test_purchasing_requests_that_are_refused(buying, arguments):
    with on(TODAY), pytest.raises(ServiceError):
        bought(buying, **arguments)


def test_purchasing_needs_report_order_and_supplier_permission(buying):
    with on(TODAY):
        for user in (buying.stock, buying.cashier):
            with pytest.raises(PermissionDenied):
                service.procurement_report(user)


# ---------------------------------------------------------------- baskets
@pytest.fixture
def baskets(shop):
    """17 sales: milk+bread 6, milk 2, bread+jam 5, milk+jam 4, and one cancelled milk+jam."""
    with on(ago(5)):
        shop.milk = shop.product("MILK", price="2.00")
        shop.bread = shop.product("BREAD", price="1.00")
        shop.jam = shop.product("JAM", price="4.00")
        for product in (shop.milk, shop.bread, shop.jam):
            shop.stocked(product, 100)

        def sell(*products):
            return sales.checkout(
                shop.cashier, lines=[{"product_id": p.id, "qty": "1"} for p in products],
                payments=[{"method": "CASH", "amount": "100"}], idempotency_key=key("basket"),
            )

        for count, products in (
            (6, (shop.milk, shop.bread)), (2, (shop.milk,)), (5, (shop.bread, shop.jam)),
            (4, (shop.milk, shop.jam)),
        ):
            for _ in range(count):
                sell(*products)
        # Counted, this one would make milk and jam a fifth time.
        sales.cancel_sale(shop.manager, sell(shop.milk, shop.jam).id, "mistake")
    return shop


def test_pairs(baskets):
    with on(TODAY):
        result = service.basket_report(baskets.manager)
    assert value(result, "transactions") == 17
    assert [(r["name"], r["other_name"], r["sales_together"]) for r in result["items"]] == [
        ("Product MILK", "Product BREAD", 6), ("Product BREAD", "Product JAM", 5)
    ]
    first, second = result["items"]
    assert (first["share_of_first_pct"], first["share_of_other_pct"], first["lift"]) == ("50.00", "54.55", "0.77")
    assert (second["share_of_first_pct"], second["share_of_other_pct"], second["lift"]) == (
        "45.45", "55.56", "0.86"
    )
    assert result["total_count"] == 2


def test_pairs_of_one_product_and_a_higher_minimum(baskets):
    with on(TODAY):
        jam = service.basket_report(baskets.manager, product_id=baskets.jam.id)
        frequent = service.basket_report(baskets.manager, min_sales=6)
        with pytest.raises(ServiceError):
            service.basket_report(baskets.manager, min_sales=4)
        with pytest.raises(ServiceError):
            service.basket_report(
                baskets.manager, period="custom", from_date=date(2025, 3, 1), to_date=TODAY
            )
    (pair,) = jam["items"]
    assert (pair["name"], pair["other_name"], pair["share_of_first_pct"]) == (
        "Product JAM", "Product BREAD", "55.56"
    )
    assert frequent["total_count"] == 1


def test_sale_sizes(baskets):
    with on(TODAY):
        result = service.basket_report(baskets.manager)
    # Values: 2.00 twice, 3.00 six times, 5.00 five times, 6.00 four times.
    assert [value(result, n) for n in ("smallest_value", "median_value", "largest_value", "p90_value")] == [
        "2.00", "5.00", "6.00", "6.00"
    ]
    assert value(result, "avg_transaction_value") == "4.18"
    assert value(result, "median_lines") == "2.0"
    counts = {(r["measure"], r["band"]): r["transactions"] for r in result["distribution"]}
    assert [counts[("Lines", band)] for band in ("1 line", "2 to 3 lines", "4 to 5 lines")] == [2, 15, 0]
    assert [r["transactions"] for r in result["distribution"] if r["measure"] == "Value"] == [2, 11, 4, 0]


def test_baskets_before_any_sale(shop):
    with on(TODAY):
        result = service.basket_report(shop.manager)
    assert result["quality"]["status"] == "not_recorded"
    assert value(result, "transactions") is None
    assert result["items"] == result["distribution"] == []


def test_baskets_need_sales_and_report_permission(baskets):
    with on(TODAY), pytest.raises(PermissionDenied):
        service.basket_report(baskets.cashier)

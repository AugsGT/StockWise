"""Stock value and stock performance against values worked by hand."""

from datetime import timedelta

import pytest

from apps.analytics import queries, service
from apps.catalog import services as catalog
from apps.core.errors import PermissionDenied, ServiceError
from apps.forecasting import stats
from apps.inventory import services as inventory
from tests.analytics_helpers import TODAY, ago, on, row, value


@pytest.fixture
def stockroom(shop):
    """Today A holds 4 at 2.00, B holds 3 at 5.00 in quarantine and C holds 2 expired at 1.50.

    A: 10 received 20 days ago, 4 sold 10 days ago, 1 wasted 5 days ago, 1 written off 2 days ago.
    """
    with on(ago(40)):
        shop.bakery = catalog.create_reference(shop.manager, "category", {"name": "Bakery"})
        shop.a = shop.product("A", price="3.00")
        shop.b = shop.product("B")
        shop.c = shop.product("C", category_id=shop.bakery.id)
        shop.b_batch = shop.stocked(shop.b, 3, expiry=200, cost="5.00")
        shop.stocked(shop.c, 2, expiry=35, cost="1.50")  # expires 5 days before TODAY
    with on(ago(20)):
        shop.a_batch = shop.stocked(shop.a, 10, expiry=80, cost="2.00")
    with on(ago(10)):
        shop.sell(shop.a, 4)
    with on(ago(5)):
        inventory.record_wastage(
            shop.manager, batch_id=shop.a_batch.id, qty="1", reason_code="DAMAGED", idempotency_key="waste-a"
        )
    with on(ago(2)):
        inventory.adjust_stock(
            shop.manager, batch_id=shop.a_batch.id, qty="-1", reason="miscount", idempotency_key="adjust-a"
        )
    with on(TODAY, 9):
        inventory.set_hold_status(shop.manager, shop.b_batch.id, "QUARANTINED", "check")
    return shop


def worth(shop, **arguments):
    return service.inventory_value_report(shop.manager, **arguments)


def performance(shop, **arguments):
    return service.inventory_performance_report(shop.manager, **arguments)


def test_value_now(stockroom):
    with on(TODAY):
        result = worth(stockroom)
    assert [value(result, n) for n in ("stock_value", "sellable_value", "held_value", "expired_value")] == [
        "26.00", "8.00", "15.00", "3.00"
    ]
    dairy = row(result, name="Dairy")
    assert (dairy["stock_value"], dairy["share_pct"]) == ("23.00", "88.46")
    assert row(result, name="Bakery")["expired_value"] == "3.00"
    assert result["period"] is None


def test_value_now_by_product_and_as_one_total(stockroom):
    with on(TODAY):
        products = worth(stockroom, group_by="product")
        total = worth(stockroom, group_by="none")
    assert [r["name"] for r in products["items"]] == ["Product B", "Product A", "Product C"]
    assert row(products, name="Product A")["quantity"] == "4.000"
    assert total["items"] == []
    assert value(total, "stock_value") == "26.00"


def test_value_now_equals_the_existing_valuation_report(stockroom):
    with on(TODAY):
        result = worth(stockroom)
        old = queries.valuation()["totals"]
    for name, key in (("sellable_value", "sellable"), ("held_value", "held"), ("expired_value", "expired")):
        assert float(value(result, name)) == float(old[key])


@pytest.mark.parametrize("before, total, unexpired, expired", [
    (15, "38.00", "38.00", "0.00"),  # A 10 at 2.00, B 15.00, C 3.00 not yet expired
    (4, "28.00", "25.00", "3.00"),   # A 5 left, C expired the day before
    (1, "26.00", "23.00", "3.00"),   # nothing moved since, so the same total as today
])
def test_value_on_a_past_date(stockroom, before, total, unexpired, expired):
    with on(TODAY):
        result = worth(stockroom, on_date=ago(before))
    assert [value(result, n) for n in ("stock_value", "unexpired_value", "expired_value")] == [
        total, unexpired, expired
    ]
    assert "held_value" not in result["totals"]
    assert any("quarantined stock is not separated" in note for note in result["quality"]["notes"])


def test_value_before_any_stock_is_not_zero(stockroom):
    with on(TODAY):
        result = worth(stockroom, on_date=ago(41))
        with pytest.raises(ServiceError):
            worth(stockroom, on_date=TODAY + timedelta(days=1))
    assert result["quality"]["status"] == "not_recorded"
    assert value(result, "stock_value") is None
    assert result["items"] == []


def test_opening_stock_in_the_value_is_disclosed(shop):
    with on(TODAY):
        product = shop.product("MILK")
        shop.receive(shop.line(product, 4, cost="1.25"), kind="OPENING")
        result = worth(shop)
    notes = " ".join(result["quality"]["notes"])
    assert "5.00 of this value uses costs entered with opening stock" in notes
    assert "excludes purchase tax" in notes


def test_performance(stockroom):
    with on(TODAY):
        result = performance(stockroom)
    a = row(result, name="Product A")
    assert (a["sellable_qty"], a["stock_value"]) == ("4.000", "8.00")
    assert (a["units"], a["cogs"], a["loss_value"], a["adjustment_value"]) == ("4.000", "8.00", "2.00", "-2.00")
    # Closing value: 10 days at 20, 5 at 12, 3 at 10 and 3 at 8 make 314 over 30 days.
    assert a["turns"] == "0.76"
    assert (a["last_sale_date"], a["days_since_sale"]) == (str(ago(10)), 10)
    b = row(result, name="Product B")
    assert (b["sellable_qty"], b["turns"], b["last_sale_date"], b["days_since_sale"]) == (
        "0.000", "0.00", None, 40
    )
    assert [value(result, n) for n in ("stock_value", "cogs", "loss_value", "adjustment_value", "turns")] == [
        "26.00", "8.00", "2.00", "-2.00", "0.28"
    ]


def test_cover_and_stockouts_need_daily_statistics(stockroom):
    with on(TODAY):
        without = performance(stockroom)
        stats.rebuild()
        result = performance(stockroom)
    assert row(without, name="Product A")["days_of_cover"] is None
    assert row(without, name="Product A")["stockout_days"] is None
    assert any("have not been built" in note for note in without["quality"]["notes"])
    # A sold 4 on its 19 complete days in stock, and holds 4: 19 days of cover.
    assert row(result, name="Product A")["days_of_cover"] == "19.0"
    assert row(result, name="Product A")["stockout_days"] == 1  # empty before its first delivery that day
    assert row(result, name="Product B")["stockout_days"] == 1  # quarantined today
    assert row(result, name="Product C")["stockout_days"] == 5  # expired five days ago
    assert row(result, name="Product B")["days_of_cover"] is None


def test_stale_statistics_are_reported(stockroom):
    with on(ago(35)):
        stats.rebuild()
    with on(TODAY):
        result = performance(stockroom)
    notes = " ".join(result["quality"]["notes"])
    assert "before this period" in notes
    assert row(result, name="Product A")["stockout_days"] is None


@pytest.mark.parametrize("number, names", [
    (10, {"Product A", "Product B", "Product C"}),  # A's last sale was exactly 10 days ago
    (11, {"Product B", "Product C"}),
])
def test_not_sold_for_some_days(stockroom, number, names):
    with on(TODAY):
        result = performance(stockroom, min_days_without_sale=number, sort_by="days_since_sale")
    assert {r["name"] for r in result["items"]} == names


def test_a_new_product_is_marked(stockroom):
    with on(ago(3)):
        stockroom.stocked(stockroom.product("D"), 2)
    with on(TODAY):
        result = performance(stockroom, min_days_without_sale=30)
    assert row(result, name="Product D")["new_product"] == "yes"
    assert row(result, name="Product B")["new_product"] == "no"


def test_performance_by_category_and_filtered(stockroom):
    with on(TODAY):
        result = performance(stockroom, group_by="category")
        bakery = performance(stockroom, category="Bakery")
        one = performance(stockroom, product_ids=[stockroom.a.id])
    dairy = row(result, name="Dairy")
    assert (dairy["products"], dairy["stock_value"], dairy["cogs"], dairy["days_since_sale"]) == (
        2, "23.00", "8.00", 10
    )
    assert "sellable_qty" not in dairy  # quantities with different units are not added
    assert [r["name"] for r in bakery["items"]] == ["Product C"]
    assert value(one, "stock_value") == "8.00"


@pytest.mark.parametrize("arguments", [
    {"group_by": "supplier"},
    {"sort_by": "name"},
    {"group_by": "category", "sort_by": "days_of_cover"},
    {"group_by": "category", "min_days_without_sale": 30},
    {"min_days_without_sale": 0},
    {"category": "Frozen"},
])
def test_requests_that_are_refused(stockroom, arguments):
    with on(TODAY), pytest.raises(ServiceError):
        performance(stockroom, **arguments)


def test_stock_reports_need_stock_and_report_permission(stockroom):
    with on(TODAY):
        for user in (stockroom.stock, stockroom.cashier):
            with pytest.raises(PermissionDenied):
                service.inventory_value_report(user)
            with pytest.raises(PermissionDenied):
                service.inventory_performance_report(user)

"""Sales and profit figures against values worked by hand."""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from apps.analytics import queries, service
from apps.catalog import services as catalog
from apps.core import config_values
from apps.core.errors import PermissionDenied, ServiceError
from apps.forecasting import stats
from apps.sales import services as sales
from apps.sales.models import Sale
from apps.stocktake import services as stocktake
from apps.stocktake.models import StocktakeLine
from tests.analytics_helpers import TODAY, ago, give_back, on, row, taxed_product, value
from tests.conftest import days


def report(shop, **arguments):
    return service.sales_report(shop.manager, **arguments)


def worked_example(shop):
    """Plan section 4.3: price 118.00 with 18% tax inside, cost 70, 3 sold with 18.00 off."""
    product = taxed_product(shop, "TV", "118.00", restock_returns=True)
    shop.stocked(product, 10, expiry=60, cost="70")
    sale = shop.sell(product, 3, actor=shop.manager, discount="18.00")
    return product, sale


def test_worked_example_sale(shop):
    with on(TODAY):
        worked_example(shop)
        result = report(shop, period="today")
    expected = {
        "sales_value": "336.00", "refunds": "0.00", "net_sales": "336.00", "net_revenue": "284.75",
        "cogs": "210.00", "gross_profit": "74.75", "margin_pct": "26.25", "discounts": "18.00",
        "avg_transaction_value": "336.00", "units": "3.000", "returned_units": "0.000",
    }
    for name, figure in expected.items():
        assert value(result, name) == figure, name
    assert value(result, "transactions") == 1


def test_worked_example_with_a_return(shop):
    with on(TODAY):
        _, sale = worked_example(shop)
        give_back(shop, sale, 1)
        result = report(shop, period="today")
    assert value(result, "refunds") == "112.00"
    assert value(result, "net_sales") == "224.00"
    assert value(result, "net_revenue") == "189.83"
    assert value(result, "cogs") == "140.00"
    assert value(result, "gross_profit") == "49.83"
    assert value(result, "margin_pct") == "26.25"
    assert value(result, "returned_units") == "1.000"
    # Sales value and average transaction are before refunds.
    assert value(result, "sales_value") == "336.00"
    assert value(result, "avg_transaction_value") == "336.00"


def test_a_disposed_return_leaves_profit_unchanged_and_shows_as_a_loss(shop):
    with on(TODAY):
        _, sale = worked_example(shop)
        give_back(shop, sale, 1, "DISPOSE")
        result = report(shop, period="today")
        losses = service.inventory_performance_report(shop.manager, period="today")
    assert value(result, "gross_profit") == "49.83"
    assert value(losses, "loss_value") == "70.00"


def test_a_return_in_a_later_month_counts_in_that_month(shop):
    with on(date(2026, 2, 10)):
        _, sale = worked_example(shop)
    with on(TODAY):
        give_back(shop, sale, 1)
        february = report(shop, period="last_month")
        march = report(shop, period="this_month", compare="previous_period")
    assert value(february, "net_revenue") == "284.75"
    assert march["totals"]["net_revenue"]["value"] == "-94.92"
    assert march["totals"]["cogs"]["value"] == "-70.00"
    assert march["totals"]["gross_profit"]["value"] == "-24.92"
    assert march["totals"]["margin_pct"]["value"] is None


def test_no_percentage_from_a_negative_earlier_value(shop):
    with on(date(2026, 1, 20)):
        _, sale = worked_example(shop)
    with on(date(2026, 2, 5)):
        give_back(shop, sale, 3)
    with on(TODAY):
        shop.sell(sale.lines.get().product, 1)
        result = report(
            shop, period="this_month", compare="custom", compare_from=date(2026, 2, 1),
            compare_to=date(2026, 2, 28),
        )
    entry = result["totals"]["net_revenue"]
    assert entry["previous"] == "-284.75"
    assert (entry["change_pct"], entry["change_note"]) == (None, "the earlier value is negative")


def test_a_line_returned_in_two_parts_nets_to_exactly_zero(shop):
    """Amounts chosen so that rounding each part on its own would leave a cent behind."""
    with on(TODAY):
        product = taxed_product(shop, "PIN", "0.35", restock_returns=True)
        shop.stocked(product, 10, cost="0.1150")
        sale = shop.sell(product, 3)
        give_back(shop, sale, 1)
        give_back(shop, sale, 2)
        result = report(shop, period="today")
    for name in ("net_sales", "net_revenue", "cogs", "gross_profit"):
        assert value(result, name) == "0.00", name
    assert value(result, "refunds") == "1.05"
    assert value(result, "returned_units") == "3.000"


def test_tax_added_on_top_and_the_mixed_setting_is_disclosed(shop):
    with on(TODAY):
        product = shop.product("EX", price="100.00")
        shop.stocked(product, 10, cost="60")
        shop.sell(product, 1)  # 100.00 including 10%: 90.91 without tax
        config_values.set_value(shop.admin, "prices_include_tax", "false")
        shop.sell(product, 2, payment="220.00")  # 200.00 plus 20.00 tax
        result = report(shop, period="today")
    assert value(result, "sales_value") == "320.00"
    assert value(result, "net_revenue") == "290.91"
    assert value(result, "cogs") == "180.00"
    assert any("mix amounts with and without tax" in note for note in result["quality"]["notes"])


def test_one_line_from_two_batches_at_different_costs(shop):
    with on(TODAY):
        product = shop.product("MILK")
        shop.stocked(product, 2, expiry=5, cost="1.00")
        shop.stocked(product, 10, expiry=30, cost="1.50")
        shop.sell(product, 5)
        result = report(shop, period="today")
    assert value(result, "cogs") == "6.50"
    assert value(result, "transactions") == 1


def test_later_cost_and_price_changes_do_not_change_history(shop):
    with on(ago(10)):
        product = shop.product("MILK", price="2.20")
        shop.stocked(product, 10, cost="1.00")
        shop.sell(product, 2)
    with on(TODAY):
        catalog.update_product(shop.manager, product.id, {"sell_price": "9.00", "default_cost": "8"})
        result = report(shop, period="last_30_days")
    assert value(result, "sales_value") == "4.40"
    assert value(result, "cogs") == "2.00"


def test_cancelled_sales_are_left_out(shop):
    with on(TODAY):
        product = shop.product("MILK")
        shop.stocked(product, 10)
        shop.sell(product, 1)
        wrong = shop.sell(product, 4)
        sales.cancel_sale(shop.manager, wrong.id, "mistake")
        result = report(shop, period="today")
    assert value(result, "sales_value") == "2.20"
    assert value(result, "transactions") == 1
    assert value(result, "cogs") == "1.00"
    assert value(result, "refunds") == "0.00"


def test_stock_found_at_a_stocktake_is_an_estimate(shop):
    with on(TODAY):
        product = shop.product("MILK", default_cost="0.80")
        shop.stocked(product, 1, expiry=60)
        session = stocktake.start(shop.manager, "Count")
        stocktake.add_found_batch(
            shop.stock, session.id, product_id=product.id, batch_number="FOUND", qty="4",
            expiry_date=str(days(5)),
        )
        counted = session.lines.filter(batch__isnull=False).get()
        stocktake.count(shop.stock, session.id, {counted.id: "1"})
        stocktake.submit(shop.stock, session.id)
        found = StocktakeLine.objects.get(session=session, batch__isnull=True)
        stocktake.decide(shop.manager, session.id, {found.id: ("ACCEPT", "found on shelf")})
        stocktake.approve(shop.manager, session.id)
        shop.sell(product, 3)  # the found batch expires first
        result = report(shop, period="today")
    assert value(result, "cogs") == "2.40"
    assert result["quality"]["status"] != "complete"
    assert any("2.40" in note and "default cost" in note for note in result["quality"]["notes"])


def test_zero_cost_is_reported(shop):
    with on(ago(1)):
        product = shop.product("FREE")
        shop.stocked(product, 10, cost="0")
        shop.sell(product, 2)
    with on(TODAY):
        result = report(shop, period="yesterday")
    assert value(result, "cogs") == "0.00"
    assert result["quality"]["status"] == "includes_estimates"
    assert any("2.000 units" in note for note in result["quality"]["notes"])


def test_opening_stock_costs_and_the_tax_limitation_are_disclosed(shop):
    with on(ago(1)):
        product = shop.product("MILK")
        shop.receive(shop.line(product, 10, cost="1.25"), kind="OPENING")
        shop.sell(product, 2)
    with on(TODAY):
        result = report(shop, period="yesterday")
    notes = " ".join(result["quality"]["notes"])
    assert result["quality"]["status"] == "complete"
    assert "2.50 of cost of goods sold uses costs entered with opening stock" in notes
    assert "exclude purchase tax" in notes


def test_a_period_before_history_is_not_zero(shop):
    with on(ago(3)):
        product = shop.product("MILK")
        shop.stocked(product, 10)
        shop.sell(product, 2)
    with on(TODAY):
        before = report(shop, period="last_month", group_by="product")
        partly = report(shop, period="this_month", compare="previous_period", group_by="product")
        quiet = report(shop, period="yesterday")
    assert before["quality"]["status"] == "not_recorded"
    assert value(before, "net_revenue") is None
    assert before["items"] == []
    assert partly["quality"]["status"] == "partial"
    assert partly["totals"]["net_revenue"]["previous"] is None
    assert partly["totals"]["net_revenue"]["change_pct"] is None
    assert partly["items"][0]["change_note"] == "the earlier period is not recorded"
    # A day inside recorded history with no sales is zero.
    assert value(quiet, "net_revenue") == "0.00"


def test_with_no_sales_at_all_nothing_is_recorded(shop):
    with on(TODAY):
        result = report(shop, period="this_month", group_by="day", include_trend=True)
    assert result["quality"]["status"] == "not_recorded"
    assert value(result, "sales_value") is None
    assert result["items"] == []
    assert result["trend"]["verdict"] == "not_enough_history"


def test_no_percentage_when_the_earlier_value_is_zero(shop):
    with on(ago(10)):
        product = shop.product("MILK")
        shop.stocked(product, 10)
        shop.sell(product, 1)
    with on(TODAY):
        shop.sell(product, 2)
        result = report(shop, period="today", compare="previous_period")
    entry = result["totals"]["net_revenue"]
    assert (entry["value"], entry["previous"]) == ("4.00", "0.00")
    assert (entry["change_pct"], entry["change_note"]) == (None, "the earlier value is zero")
    assert any("not finished" in note for note in result["quality"]["notes"])


def test_the_day_changes_at_midnight_in_the_store_timezone(shop):
    with on(ago(1), 23, 59):
        product = shop.product("MILK")
        shop.stocked(product, 10)
        shop.sell(product, 1)
    with on(TODAY, 0, 1):
        shop.sell(product, 2)
        today = report(shop, period="today")
        yesterday = report(shop, period="yesterday")
        hours = report(shop, period="custom", from_date=ago(1), to_date=TODAY, group_by="hour")
    assert value(today, "units") == "2.000"
    assert value(yesterday, "units") == "1.000"
    assert [(r["hour"], r["units"]) for r in hours["items"]] == [("00:00", "2.000"), ("23:00", "1.000")]


def test_year_on_year_needs_the_earlier_year(shop):
    with on(date(2025, 3, 18)):
        product = shop.product("MILK")
        shop.stocked(product, 20, expiry=500)
        shop.sell(product, 2)
    with on(TODAY):
        shop.sell(product, 3)
        known = report(shop, period="today", compare="previous_year")
        unknown = report(shop, period="this_month", compare="previous_year")
    assert known["totals"]["net_revenue"]["change_pct"] == "50.00"
    assert unknown["totals"]["net_revenue"]["change_pct"] is None


@pytest.fixture
def week(shop):
    """Two categories, three products and sales on several days, with one return."""
    with on(ago(20), 9):
        shop.bakery = catalog.create_reference(shop.manager, "category", {"name": "Bakery"})
        shop.milk = shop.product("MILK", price="2.20", restock_returns=True)
        shop.bread = shop.product("BREAD", price="1.10", category_id=shop.bakery.id)
        shop.cheese = taxed_product(shop, "CHEESE", "5.90")
        shop.stocked(shop.milk, 100, expiry=90, cost="1.3333")
        shop.stocked(shop.bread, 100, expiry=90, cost="0.4567")
        shop.stocked(shop.cheese, 100, expiry=90, cost="3.1415")
    sold = [(16, 9, "milk", 3), (14, 10, "bread", 7), (9, 18, "cheese", 2), (8, 18, "milk", 5),
            (3, 9, "bread", 1), (2, 11, "milk", 2), (0, 12, "cheese", 1)]
    first = None
    for before, hour, name, qty in sold:
        with on(ago(before), hour):
            sale = shop.sell(getattr(shop, name), qty)
            first = first or sale
    with on(ago(1), 16):
        give_back(shop, first, 1)
    return shop


@pytest.mark.parametrize("group", ["product", "category", "day", "week", "month", "weekday", "hour"])
def test_rows_add_up_to_the_total(week, group):
    with on(TODAY):
        result = report(week, period="last_30_days", group_by=group, limit=100)
    assert not result["truncated"]
    for name in ("sales_value", "refunds", "net_revenue", "cogs", "gross_profit", "units", "returned_units",
                 "discounts"):
        assert sum(D(item[name]) for item in result["items"]) == D(value(result, name)), name


def test_sales_value_equals_the_existing_sales_report(week):
    with on(TODAY):
        result = report(week, period="last_30_days")
        old = queries.sales_summary(ago(29), TODAY)
    assert D(value(result, "sales_value")) == sum(r["sales_total"] for r in old)
    assert D(value(result, "net_sales")) == sum(r["net"] for r in old)
    assert value(result, "transactions") == sum(r["sales"] for r in old)


def test_totals_match_plain_sql(week):
    """A second calculation that shares no code with the service."""
    from django.db import connection

    with on(TODAY):
        result = report(week, period="last_30_days")
    with connection.cursor() as cursor:
        cursor.execute(
            """SELECT sum(l.line_total), sum(l.line_total - l.tax_amount), sum(l.qty)
                 FROM sale_line l JOIN sale s ON s.id = l.sale_id WHERE s.status = 'COMPLETED'"""
        )
        sales_value, revenue, units = cursor.fetchone()
        cursor.execute("SELECT sum(round(qty * unit_cost, 2)) FROM sale_allocation")
        cost = cursor.fetchone()[0]
        cursor.execute(
            """SELECT sum(r.refund_amount),
                      sum(r.refund_amount - round(l.tax_amount * r.refund_amount / l.line_total, 2)),
                      sum(round(r.qty * a.unit_cost, 2))
                 FROM sale_return_line r JOIN sale_allocation a ON a.id = r.allocation_id
                 JOIN sale_line l ON l.id = a.sale_line_id"""
        )
        refunds, refunds_without_tax, returned_cost = cursor.fetchone()
    assert D(value(result, "sales_value")) == sales_value
    assert D(value(result, "units")) == units
    assert D(value(result, "refunds")) == refunds
    assert D(value(result, "net_revenue")) == revenue - refunds_without_tax
    assert D(value(result, "cogs")) == cost - returned_cost


def test_ranking_shares_and_the_limit(week):
    with on(TODAY):
        by_units = report(week, period="last_30_days", group_by="product", sort_by="units", limit=2)
        lowest = report(week, period="last_30_days", group_by="product", sort_by="units", direction="asc")
    assert [r["name"] for r in by_units["items"]] == ["Product MILK", "Product BREAD"]
    assert (by_units["total_count"], by_units["truncated"]) == (3, True)
    assert lowest["items"][0]["name"] == "Product CHEESE"
    shares = sum(D(r["share_pct"]) for r in lowest["items"])
    assert abs(shares - 100) <= D("0.02")
    assert "avg_transaction_value" not in by_units["items"][0]


def test_minimum_revenue_and_lowest_margin(week):
    with on(TODAY):
        everything = report(week, period="last_30_days", group_by="product")
        cut = D(everything["items"][1]["net_revenue"])
        large = report(
            week, period="last_30_days", group_by="product", min_net_revenue=str(cut),
            sort_by="margin_pct", direction="asc",
        )
    assert large["total_count"] == 2
    margins = [D(r["margin_pct"]) for r in large["items"]]
    assert margins == sorted(margins)


def test_category_filter_and_history_follows_a_moved_product(week):
    with on(TODAY):
        before = report(week, period="last_30_days", category="bakery")
        catalog.update_product(week.manager, week.milk.id, {"category_id": week.bakery.id})
        after = report(week, period="last_30_days", category="Bakery", group_by="product")
    assert value(before, "units") == "8.000"
    assert value(after, "units") == "18.000"
    assert {r["name"] for r in after["items"]} == {"Product MILK", "Product BREAD"}


def test_an_unknown_category_lists_the_categories(week):
    with on(TODAY), pytest.raises(ServiceError) as error:
        report(week, category="Frozen")
    assert error.value.details["categories"] == ["Bakery", "Dairy"]


def test_weekdays_show_how_many_days_each_had(week):
    with on(TODAY):
        result = report(week, period="last_week", group_by="weekday")
    assert [r["weekday"] for r in result["items"]][:2] == ["Monday", "Tuesday"]
    assert all(r["days"] == 1 for r in result["items"])


def test_a_time_series_fills_days_without_sales(week):
    with on(TODAY):
        result = report(week, period="last_7_days", group_by="day", limit=1)
    assert len(result["items"]) == 7  # a series is never cut to the limit
    assert row(result, date=str(ago(4)))["sales_value"] == "0.00"


def test_busiest_days(week):
    with on(TODAY):
        result = report(week, period="last_30_days", group_by="day", sort_by="sales_value", limit=1)
    assert result["items"][0]["date"] == str(ago(9))  # two cheese at 5.90; five milk make 11.00
    assert result["items"][0]["sales_value"] == "11.80"


def test_a_long_series_must_be_grouped_more_coarsely(week):
    with on(TODAY):
        week.stocked(week.milk, 1)
    with on(ago(150)):
        week.sell(week.stocked(week.product("OLD"), 5, expiry=400).product, 1)
    with on(TODAY), pytest.raises(ServiceError) as error:
        report(week, period="custom", from_date=ago(160), to_date=TODAY, group_by="day")
    assert error.value.details["field"] == "group_by"


def test_growth_by_product(week):
    with on(TODAY):
        result = report(
            week, period="last_week", compare="previous_period", group_by="product", sort_by="change",
            direction="asc",
        )
    # Last week (ago 9 to 3): cheese, milk, bread. The week before (ago 16 to 10): milk, bread.
    milk = row(result, name="Product MILK")
    assert (milk["units"], milk["previous_units"], milk["units_change"]) == ("5.000", "3.000", "2.000")
    bread = row(result, name="Product BREAD")
    assert result["items"][0] == bread
    cheese = row(result, name="Product CHEESE")
    assert (cheese["change_pct"], cheese["change_note"]) == (None, "the earlier value is zero")


@pytest.mark.parametrize("arguments", [
    {"group_by": "customer"},
    {"sort_by": "units"},
    {"group_by": "product", "sort_by": "change"},
    {"group_by": "day", "compare": "previous_period", "sort_by": "change"},
    {"group_by": "day", "flag_unusual": True},
    {"min_net_revenue": "5"},
    {"group_by": "product", "sort_by": "revenue"},
    {"group_by": "product", "limit": 101},
    {"group_by": "product", "direction": "up"},
    {"product_ids": []},
    {"period": "custom", "from_date": ago(400), "to_date": TODAY, "group_by": "hour"},
])
def test_requests_that_mean_nothing_are_refused(week, arguments):
    with on(TODAY), pytest.raises(ServiceError):
        report(week, **arguments)


def test_trend_over_complete_weeks(shop):
    monday = date(2026, 1, 12)
    with on(monday):
        product = shop.product("MILK")
        shop.stocked(product, 500, expiry=300)
    for number in range(9):  # nine complete weeks with rising sales
        with on(monday + timedelta(weeks=number)):
            shop.sell(product, number + 1)
    with on(TODAY):
        result = report(
            shop, period="custom", from_date=monday, to_date=TODAY, group_by="product", include_trend=True
        )
    assert result["trend"]["verdict"] == "consistent_rise"
    assert result["trend"]["weeks"] == 9  # the unfinished week is left out
    assert result["items"][0]["trend"] == "consistent_rise"
    assert any("rose consistently" in line for line in result["observations"])


def test_an_unusual_week_and_a_stockout(shop):
    start = ago(70)
    with on(start):
        steady = shop.product("STEADY")
        gone = shop.product("GONE")
        shop.stocked(steady, 1000, expiry=300)
        shop.stocked(gone, 80, expiry=300)
    with on(ago(66)):  # sales are recorded from before the nine weeks that are compared
        shop.sell(steady, 1)
    for week_number in range(8, 0, -1):
        with on(ago(7 * week_number + 3)):
            shop.sell(steady, 10)
            shop.sell(gone, 10)
    with on(ago(3)):
        shop.sell(steady, 40)
    with on(ago(30)):
        newcomer = shop.product("NEWCOMER")
        shop.stocked(newcomer, 100)
    with on(ago(2)):
        shop.sell(newcomer, 50)
    with on(TODAY):
        stats.rebuild()
        result = report(shop, period="last_7_days", group_by="product", flag_unusual=True)
    assert row(result, name="Product STEADY")["unusual"] == "unusually_high"
    stopped = row(result, name="Product GONE")  # no sales at all in the period, still listed
    assert (stopped["unusual"], stopped["last_7_days_units"]) == ("unusually_low", "0.000")
    assert stopped["recent_stockout_days"] == 7
    # First stocked inside the nine weeks: not judged.
    assert row(result, name="Product NEWCOMER")["unusual"] is None


def test_synthetic_data_is_labelled(week):
    from apps.core.models import Setting

    Setting.objects.create(key="data_source", value="SYNTHETIC", updated_by=week.admin)
    with on(TODAY):
        result = report(week)
    assert result["data_source"] == "SYNTHETIC"
    assert any("synthetic" in note for note in result["quality"]["notes"])


def test_only_managers_and_administrators(week):
    with on(TODAY):
        report(week)
        service.sales_report(week.admin)
        for user in (week.cashier, week.stock):
            with pytest.raises(PermissionDenied):
                service.sales_report(user)


def test_results_hold_no_receipt_cashier_or_payment_details(week):
    import json

    receipts = list(Sale.objects.values_list("receipt_number", flat=True))
    with on(TODAY):
        result = report(week, period="last_30_days", group_by="product", include_trend=True)
    text = json.dumps(result)
    assert not any(number in text for number in receipts)
    assert "cashier" not in text and "reference" not in text

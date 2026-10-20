"""The ready-made questions of the Business analytics page. Each one is a fixed call, or
two, to the analytics service, so no language model is needed to answer it."""

from dataclasses import dataclass
from datetime import timedelta

from apps.analytics import periods
from apps.analytics import service as reports
from apps.core import clock, values
from apps.core.errors import ServiceError

TOPICS = ["Sales", "Profit", "Stock", "Purchasing", "Baskets"]


@dataclass
class Question:
    key: str
    topic: str
    text: str
    answer: object  # answer(user, choice) -> list of sections
    follow: tuple = ()
    needs_product: bool = False


QUESTIONS = {}


def question(key, topic, text, follow=(), needs_product=False):
    def register(function):
        QUESTIONS[key] = Question(key, topic, text, function, follow, needs_product)
        return function

    return register


def read_choice(params):
    """The period and filters from the page address."""
    period = params.get("period") or "this_month"
    compare = params.get("compare") or "previous_period"
    values.choice(period, "period", periods.NAMES)
    values.choice(compare, "comparison", ["none", "previous_period", "previous_year"])
    custom = period == "custom"
    return {
        "period": period,
        "compare": compare,
        "from_date": values.parse_date(params.get("from"), "from date", required=True) if custom else None,
        "to_date": values.parse_date(params.get("to"), "to date", required=True) if custom else None,
        "category": params.get("category") or None,
        "product_id": values.parse_int(params.get("product"), "product", required=False, minimum=1),
    }


def when(choice):
    return {key: choice[key] for key in ("period", "from_date", "to_date")}


def compared(choice, required=False):
    compare = choice["compare"]
    if required and compare == "none":
        compare = "previous_period"
    return {**when(choice), "compare": compare}


def section(title, result, columns=None, chart=None):
    return {"title": title, "result": result, "columns": columns, "chart": chart}


def _step(choice):
    """Days for a short period, then weeks, then months."""
    days = periods.resolve(choice["period"], choice["from_date"], choice["to_date"]).days
    return "day" if days <= 31 else "week" if days <= 366 else "month"


def _series_column(step):
    return {"day": "date", "week": "week_start", "month": "month_start"}[step]


# ---------------------------------------------------------------- sales
@question("sales_summary", "Sales", "How are sales going?",
          ("sales_top", "sales_declining", "sales_weekday", "profit_summary"))
def sales_summary(user, choice):
    step = _step(choice)
    result = reports.sales_report(user, **compared(choice), group_by=step, include_trend=True)
    columns = [_series_column(step), "transactions", "sales_value", "refunds", "net_revenue"]
    return [section("Sales over the period", result, columns, ("line", "net_revenue"))]


@question("sales_top", "Sales", "Which products earned the most revenue?",
          ("profit_high_low", "sales_growth", "basket_pairs"))
def sales_top(user, choice):
    result = reports.sales_report(
        user, **compared(choice), group_by="product", sort_by="net_revenue", category=choice["category"]
    )
    return [section("Products by net revenue", result, chart=("bars", "net_revenue", "previous_net_revenue"))]


@question("sales_units", "Sales", "Which products sold the most units this week?", ("sales_unusual", "stock_slow"))
def sales_units(user, choice):
    result = reports.sales_report(
        user, period="this_week", compare="previous_period", group_by="product", sort_by="units"
    )
    columns = ["name", "units", "previous_units", "units_change", "net_revenue"]
    return [section("Products by units sold this week", result, columns, ("bars", "units", "previous_units"))]


@question("sales_declining", "Sales", "Which categories are declining?", ("sales_growth", "sales_unusual"))
def sales_declining(user, choice):
    result = reports.sales_report(
        user, **compared(choice, required=True), group_by="category", sort_by="change", direction="asc",
        include_trend=True, flag_unusual=True,
    )
    columns = ["name", "net_revenue", "previous_net_revenue", "change", "change_pct", "trend", "unusual"]
    return [section("Categories, largest fall first", result, columns,
                    ("bars", "net_revenue", "previous_net_revenue"))]


@question("sales_growth", "Sales", "Which products grew the most?", ("sales_declining", "sales_top"))
def sales_growth(user, choice):
    result = reports.sales_report(
        user, **compared(choice, required=True), group_by="product", sort_by="change",
        category=choice["category"],
    )
    columns = ["name", "net_revenue", "previous_net_revenue", "change", "change_pct", "units_change"]
    return [section("Products, largest rise first", result, columns,
                    ("bars", "net_revenue", "previous_net_revenue"))]


@question("sales_weekday", "Sales", "Which weekdays are busiest?", ("sales_days", "sales_today"))
def sales_weekday(user, choice):
    result = reports.sales_report(user, **when(choice), group_by="weekday")
    columns = ["weekday", "days", "transactions", "sales_value", "avg_sales_per_day"]
    return [section("Sales by weekday", result, columns, ("bars", "avg_sales_per_day"))]


@question("sales_days", "Sales", "Which days had the highest sales?", ("sales_weekday", "sales_summary"))
def sales_days(user, choice):
    result = reports.sales_report(user, **when(choice), group_by="day", sort_by="sales_value", limit=10)
    columns = ["date", "transactions", "sales_value", "net_revenue"]
    return [section("The ten highest days", result, columns, ("bars", "sales_value"))]


@question("sales_today", "Sales", "How are sales today?", ("sales_summary", "sales_weekday"))
def sales_today(user, choice):
    result = reports.sales_report(user, period="today", compare="previous_period", group_by="hour")
    columns = ["hour", "transactions", "sales_value", "previous_net_revenue", "net_revenue"]
    return [section("Today by hour, against yesterday", result, columns,
                    ("bars", "net_revenue", "previous_net_revenue"))]


@question("sales_trend", "Sales", "Is revenue trending up or down?", ("sales_declining", "sales_unusual"))
def sales_trend(user, choice):
    today = clock.today()
    start = today - timedelta(days=today.weekday(), weeks=13)
    result = reports.sales_report(
        user, period="custom", from_date=start, to_date=today, group_by="week", include_trend=True
    )
    columns = ["week_start", "transactions", "sales_value", "net_revenue"]
    return [section("The last 13 weeks and this one", result, columns, ("line", "net_revenue"))]


@question("sales_unusual", "Sales", "What was unusual in the last 7 days?", ("sales_units", "stock_out"))
def sales_unusual(user, choice):
    result = reports.sales_report(user, period="last_7_days", group_by="product", flag_unusual=True)
    columns = ["name", "unusual", "last_7_days_units", "typical_week_units", "recent_stockout_days",
               "net_revenue"]
    return [section("Products against their usual week", result, columns)]


# ---------------------------------------------------------------- profit
@question("profit_summary", "Profit", "How much gross profit did we make?",
          ("profit_top", "profit_category", "profit_high_low"))
def profit_summary(user, choice):
    step = _step(choice)
    result = reports.sales_report(user, **compared(choice), group_by=step)
    columns = [_series_column(step), "net_revenue", "cogs", "gross_profit", "margin_pct"]
    return [section("Gross profit over the period", result, columns, ("line", "gross_profit"))]


@question("profit_top", "Profit", "Which products make the most gross profit?",
          ("profit_lowest", "profit_category"))
def profit_top(user, choice):
    result = reports.sales_report(
        user, **compared(choice), group_by="product", sort_by="gross_profit", category=choice["category"]
    )
    columns = ["name", "net_revenue", "cogs", "gross_profit", "margin_pct", "profit_share_pct",
               "previous_gross_profit"]
    return [section("Products by gross profit", result, columns,
                    ("bars", "gross_profit", "previous_gross_profit"))]


@question("profit_high_low", "Profit", "Which high-revenue products have low margins?",
          ("profit_top", "profit_lowest"))
def profit_high_low(user, choice):
    top = reports.sales_report(user, **when(choice), group_by="product", sort_by="net_revenue", limit=20)
    if not top["items"]:
        return [section("Products by margin", top)]
    result = reports.sales_report(
        user, **when(choice), group_by="product", sort_by="margin_pct", direction="asc",
        min_net_revenue=top["items"][-1]["net_revenue"],
    )
    columns = ["name", "net_revenue", "gross_profit", "margin_pct"]
    return [section("The top 20 products by revenue, lowest margin first", result, columns,
                    ("bars", "margin_pct"))]


@question("profit_category", "Profit", "How profitable is each category?", ("profit_top", "profit_summary"))
def profit_category(user, choice):
    result = reports.sales_report(user, **compared(choice), group_by="category", sort_by="gross_profit")
    columns = ["name", "net_revenue", "cogs", "gross_profit", "margin_pct", "previous_margin_pct"]
    return [section("Categories by gross profit", result, columns,
                    ("bars", "gross_profit", "previous_gross_profit"))]


@question("profit_lowest", "Profit", "Which products have the lowest margins?",
          ("profit_high_low", "buy_costs"))
def profit_lowest(user, choice):
    result = reports.sales_report(
        user, **when(choice), group_by="product", sort_by="margin_pct", direction="asc",
        category=choice["category"],
    )
    columns = ["name", "units", "net_revenue", "gross_profit", "margin_pct"]
    return [section("Products, lowest margin first", result, columns, ("bars", "margin_pct"))]


@question("profit_months", "Profit", "What was gross profit in recent months?", ("profit_summary", "profit_top"))
def profit_months(user, choice):
    start = clock.today().replace(day=1)
    for _ in range(3):
        start = (start - timedelta(days=1)).replace(day=1)
    result = reports.sales_report(
        user, period="custom", from_date=start, to_date=clock.today(), group_by="month"
    )
    columns = ["month_start", "net_revenue", "cogs", "gross_profit", "margin_pct"]
    return [section("Three full months and this month so far", result, columns, ("bars", "gross_profit"))]


# ---------------------------------------------------------------- stock
@question("stock_value_category", "Stock", "What is our stock worth, by category?",
          ("stock_value_product", "stock_turns"))
def stock_value_category(user, choice):
    result = reports.inventory_value_report(user, group_by="category", limit=100)
    return [section("Stock value now, at cost", result, chart=("bars", "stock_value"))]


@question("stock_value_product", "Stock", "Which products tie up the most money?", ("stock_unsold", "stock_slow"))
def stock_value_product(user, choice):
    result = reports.inventory_value_report(user, group_by="product")
    return [section("Products by stock value now, at cost", result, chart=("bars", "stock_value"))]


@question("stock_unsold", "Stock", "What has not sold in 30 days?", ("stock_slow", "stock_value_product"))
def stock_unsold(user, choice):
    result = reports.inventory_performance_report(
        user, period="last_30_days", min_days_without_sale=30, sort_by="days_since_sale",
        category=choice["category"],
    )
    columns = ["name", "category", "sellable_qty", "stock_value", "last_sale_date", "days_since_sale",
               "new_product"]
    return [section("Stock without a sale in 30 days", result, columns)]


@question("stock_slow", "Stock", "Which stock will last the longest?", ("stock_unsold", "stock_turns"))
def stock_slow(user, choice):
    result = reports.inventory_performance_report(
        user, **when(choice), sort_by="days_of_cover", category=choice["category"]
    )
    columns = ["name", "sellable_qty", "stock_value", "units", "days_of_cover", "days_since_sale"]
    return [section("Products by days of cover", result, columns, ("bars", "days_of_cover"))]


@question("stock_out", "Stock", "What ran out of stock?", ("sales_unusual", "stock_slow"))
def stock_out(user, choice):
    result = reports.inventory_performance_report(user, **when(choice), sort_by="stockout_days")
    columns = ["name", "category", "sellable_qty", "units", "stockout_days"]
    return [section("Products by days out of stock", result, columns, ("bars", "stockout_days"))]


@question("stock_waste", "Stock", "Where do we lose stock to waste and expiry?",
          ("stock_slow", "stock_value_category"))
def stock_waste(user, choice):
    result = reports.inventory_performance_report(user, **when(choice), sort_by="loss_value")
    columns = ["name", "category", "units", "loss_value", "adjustment_value"]
    return [section("Products by loss at cost", result, columns, ("bars", "loss_value"))]


@question("stock_turns", "Stock", "How quickly does stock turn over?", ("stock_slow", "stock_unsold"))
def stock_turns(user, choice):
    result = reports.inventory_performance_report(
        user, **when(choice), group_by="category", sort_by="turns", limit=100
    )
    columns = ["name", "products", "stock_value", "cogs", "turns"]
    return [section("Categories by inventory turns", result, columns, ("bars", "turns"))]


# ---------------------------------------------------------------- purchasing
@question("buy_total", "Purchasing", "How much did we receive from suppliers?",
          ("buy_suppliers", "buy_products", "buy_outstanding"))
def buy_total(user, choice):
    step = "month" if _step(choice) != "day" else "none"
    result = reports.procurement_report(user, **compared(choice), group_by=step)
    return [section("Goods received", result, chart=("bars", "purchase_value"))]


@question("buy_suppliers", "Purchasing", "What did each supplier deliver?", ("buy_pairs", "buy_costs"))
def buy_suppliers(user, choice):
    result = reports.procurement_report(user, **compared(choice), group_by="supplier")
    return [section("Goods received by supplier", result, chart=("bars", "purchase_value"))]


@question("buy_products", "Purchasing", "Which products did we buy most of?", ("buy_pairs", "buy_costs"))
def buy_products(user, choice):
    result = reports.procurement_report(user, **compared(choice), group_by="product", sort_by="value")
    return [section("Goods received by product", result, chart=("bars", "purchase_value"))]


@question("buy_pairs", "Purchasing", "What does each supplier charge per product?", ("buy_costs",))
def buy_pairs(user, choice):
    result = reports.procurement_report(user, **when(choice), group_by="supplier_product", sort_by="value")
    return [section("Goods received by supplier and product", result)]


@question("buy_costs", "Purchasing", "Whose unit costs went up?", ("buy_pairs", "profit_lowest"))
def buy_costs(user, choice):
    result = reports.procurement_report(
        user, **compared(choice, required=True), group_by="supplier_product", sort_by="avg_cost_change_pct"
    )
    columns = ["supplier_name", "name", "avg_unit_cost", "previous_avg_unit_cost", "avg_cost_change_pct",
               "purchase_value"]
    return [section("Unit cost changes, largest rise first", result, columns)]


@question("buy_outstanding", "Purchasing", "What is still to arrive?", ("buy_suppliers",))
def buy_outstanding(user, choice):
    result = reports.procurement_report(user, view="outstanding", group_by="supplier")
    return [section("Open purchase orders", result, chart=("bars", "outstanding_value"))]


@question("buy_history", "Purchasing", "How has one product's cost changed?", ("buy_costs",), needs_product=True)
def buy_history(user, choice):
    if choice["product_id"] is None:
        raise ServiceError("Choose a product.")
    today = clock.today()
    start = today.replace(year=today.year - 1, day=1)
    result = reports.procurement_report(
        user, period="custom", from_date=start, to_date=today, group_by="month",
        product_ids=[choice["product_id"]],
    )
    columns = ["month_start", "quantity", "avg_unit_cost", "purchase_value", "receipts"]
    return [section("Unit cost by month received", result, columns, ("bars", "avg_unit_cost"))]


# ---------------------------------------------------------------- baskets
@question("basket_pairs", "Baskets", "Which products are bought together?", ("basket_sizes", "sales_top"))
def basket_pairs(user, choice):
    result = reports.basket_report(user, **when(choice), product_id=choice["product_id"])
    return [section("Products in the same sale", result)]


@question("basket_sizes", "Baskets", "How large is a typical sale?", ("basket_pairs", "sales_weekday"))
def basket_sizes(user, choice):
    result = reports.basket_report(user, **when(choice), limit=1)
    # Only the sizes are wanted here.
    result.update(items=[], total_count=0, truncated=False)
    return [section("Sizes of sales", result)]

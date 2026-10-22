"""The Business analytics page and what links to and from it."""

import re
from urllib.parse import parse_qsl, urlsplit

import pytest
from django.urls import reverse

from apps.analytics import service
from apps.assistant import chat
from apps.web import charts, guided
from apps.web import analytics_display as display
from tests.analytics_helpers import TODAY, ago, on
from tests.conftest import key


@pytest.fixture
def data(shop):
    """A fortnight with a delivery, an open order, sales of two products together and a return."""
    from apps.procurement import services as orders
    from apps.sales import services as sales

    with on(ago(14)):
        shop.milk = shop.product("MILK", price="2.20", restock_returns=True)
        shop.bread = shop.product("BREAD", price="1.10")
        shop.stocked(shop.milk, 100, expiry=200)
        shop.stocked(shop.bread, 100, expiry=200)
    for before in (9, 8, 7, 2, 1, 0):
        with on(ago(before), 10):
            shop.last = sales.checkout(
                shop.cashier, payments=[{"method": "CASH", "amount": "100"}], idempotency_key=key("sale"),
                lines=[{"product_id": shop.milk.id, "qty": "2"}, {"product_id": shop.bread.id, "qty": "1"}],
            )
    with on(ago(1)):
        order = orders.create_order(
            shop.manager, supplier_id=shop.supplier.id, idempotency_key=key("order"),
            lines=[{"product_id": shop.milk.id, "qty": "10", "unit_cost": "1.10"}],
        )
        orders.approve(shop.manager, order.id, order.version)
    return shop


def address(question, **params):
    return reverse("analytics"), {"question": question, **params}


def html(client, url, params=None):
    response = client.get(url, params or {})
    assert response.status_code == 200, url
    return response.content.decode()


def check_safe(page):
    assert "<style" not in page and " style=" not in page and " onclick=" not in page
    assert page.count("<script") == page.count("<script src=")


@pytest.mark.parametrize("name", guided.QUESTIONS)
def test_every_question_answers(data, client, name):
    client.force_login(data.manager)
    with on(TODAY):
        page = html(client, *address(name, product=data.milk.id))
    check_safe(page)
    assert "How this was worked out" in page
    assert 'class="message error"' not in page, re.findall(r'class="message error"[^>]*>([^<]+)', page)


@pytest.mark.parametrize("name", guided.QUESTIONS)
@pytest.mark.parametrize("period", ["today", "last_quarter"])
def test_every_question_copes_with_little_or_no_data(shop, client, name, period):
    client.force_login(shop.manager)
    product = shop.product("MILK")
    with on(TODAY):
        page = html(client, *address(name, period=period, product=product.id))
    assert 'class="message error"' not in page, re.findall(r'class="message error"[^>]*>([^<]+)', page)
    assert "does not mean zero" in page or "As of" in page


def test_every_link_on_the_pages_works(data, client):
    """Follow-ups, drill-downs to products, suppliers, categories and sales, and related reports."""
    client.force_login(data.manager)
    found = set()
    with on(TODAY):
        for name in guided.QUESTIONS:
            page = html(client, *address(name, product=data.milk.id))
            main = page.split("<main>")[1]
            for link in re.findall(r'href="([^"#]+)"', main):
                link = link.replace("&amp;", "&")
                found.add(f"{reverse('analytics')}{link}" if link.startswith("?") else link)
        assert any(link.startswith("/sales/?") and "product=" in link for link in found)
        assert any(link.startswith("/suppliers/") for link in found)
        assert any("category=" in link for link in found)
        for link in found:
            parts = urlsplit(link)
            answer = html(client, parts.path, dict(parse_qsl(parts.query)))
            assert 'class="message error"' not in answer, link
            if parts.path == reverse("analytics"):
                assert "How this was worked out" in answer or "Choose a product above" in answer, link


def test_the_headline_shows_the_services_figures(data, client):
    client.force_login(data.manager)
    with on(TODAY):
        page = html(client, reverse("analytics"))
        direct = service.sales_report(data.manager, compare="previous_period")
    for name in ("net_revenue", "gross_profit", "margin_pct"):
        card = display.total(direct, name)
        assert f"<span>{card['label']}</span><strong>{card['value']}</strong>" in page


def test_a_custom_period_is_used_and_kept_in_links(data, client):
    client.force_login(data.manager)
    with on(TODAY):
        page = html(client, *address("sales_top", period="custom", **{"from": str(ago(2)), "to": str(ago(1))}))
    assert f"{ago(2)} to {ago(1)}" in page
    assert f"period=custom&amp;from={ago(2)}&amp;to={ago(1)}" in page


@pytest.mark.parametrize("params", [
    {"period": "forever"}, {"period": "custom"}, {"period": "custom", "from": "soon", "to": "later"},
    {"compare": "all"}, {"question": "sales_top", "category": "Nothing"}, {"question": "buy_history", "product": "x"},
    {"question": "basket_pairs", "period": "custom", "from": "2024-01-01", "to": "2026-03-01"},
])
def test_bad_choices_show_a_message(data, client, params):
    client.force_login(data.manager)
    with on(TODAY):
        page = html(client, reverse("analytics"), params)
    assert 'class="message error"' in page


def test_an_unknown_question_shows_the_menu(data, client):
    client.force_login(data.manager)
    page = html(client, *address("drop_tables"))
    assert "Which products earned the most revenue?" in page and "How this was worked out" not in page


def test_cost_history_asks_for_a_product(data, client):
    client.force_login(data.manager)
    with on(TODAY):
        page = html(client, *address("buy_history"))
    assert "Choose a product above" in page and 'class="message error"' not in page


@pytest.mark.parametrize("who, status", [("admin", 200), ("manager", 200), ("cashier", 403), ("stock", 403)])
def test_only_managers_and_administrators(data, client, who, status):
    client.force_login(getattr(data, who))
    assert client.get(reverse("analytics")).status_code == status
    menu = client.get(reverse("product-list")).content.decode()
    assert ("Business analytics" in menu) is (status == 200)


def test_signed_out_users_are_sent_to_sign_in(data, client):
    response = client.get(reverse("analytics"))
    assert response.status_code == 302 and response.url.startswith("/login/")


def test_a_slow_analysis_shows_a_message(data, client, monkeypatch):
    from django.db import connection

    def slow(*args):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(2)")

    monkeypatch.setattr(service, "TIMEOUT_MS", 100)
    monkeypatch.setattr(service.sales, "report", slow)
    client.force_login(data.manager)
    page = html(client, *address("sales_top"))
    assert "took too long" in page


def test_store_text_is_escaped_also_in_charts(shop, client):
    from apps.catalog import services as catalog

    with on(TODAY):
        product = shop.product("XSS")
        catalog.update_product(shop.manager, product.id, {"name": "<script>alert(1)</script>"})
        product.refresh_from_db()
        shop.stocked(product, 5)
        shop.sell(product, 1)
        client.force_login(shop.manager)
        page = html(client, *address("sales_top"))
    assert "<script>alert" not in page and "&lt;script&gt;alert" in page
    assert "<svg" in page


def test_synthetic_data_is_marked(data, client):
    from apps.core.models import Setting

    Setting.objects.create(key="data_source", value="SYNTHETIC", updated_by=data.admin)
    client.force_login(data.manager)
    with on(TODAY):
        page = html(client, *address("sales_top"))
    assert "synthetic demonstration data" in page


def test_the_ask_box_appears_only_with_the_language_model(data, client, settings):
    client.force_login(data.manager)
    settings.ASSISTANT_PROVIDER = "offline"
    page = html(client, reverse("analytics"))
    assert "need the language model" in page and 'name="question" maxlength' not in page
    settings.ASSISTANT_PROVIDER = "anthropic"
    page = html(client, reverse("analytics"))
    assert 'name="question" maxlength' in page and "sent to Anthropic" in page and "data-once" in page


def test_the_chosen_period_goes_to_the_model_but_is_not_stored(data, client, settings, monkeypatch):
    settings.ASSISTANT_PROVIDER = "anthropic"
    sent = []

    def respond(user, question, history=(), trace=None):
        sent.append(question)
        return "Done.", []

    monkeypatch.setattr(chat, "respond", respond)
    client.force_login(data.manager)
    with on(TODAY):
        client.post(reverse("assistant"), {"action": "ask", "question": "Sales?", "period": "last_month"})
        client.post(reverse("assistant"), {"action": "ask", "question": "Sales?", "period": "'; drop"})
    assert sent[0].startswith("Sales?") and "2026-02-01 to 2026-02-28" in sent[0]
    assert sent[1] == "Sales?"
    assert list(chat.messages(data.manager).filter(role="user").values_list("content", flat=True)) == [
        "Sales?", "Sales?"
    ]


def test_the_assistant_page_shows_analytics_tables(data, client, settings, monkeypatch):
    settings.ASSISTANT_PROVIDER = "offline"

    def answer(question, call):
        call("analyse_sales", {"group_by": "product"})
        return "See below."

    monkeypatch.setattr(chat.offline, "answer", answer)
    client.force_login(data.manager)
    with on(TODAY):
        client.post(reverse("assistant"), {"action": "ask", "question": "Sales by product"})
        page = html(client, reverse("assistant"))
    assert "How this was worked out" in page and "Product MILK" in page
    check_safe(page)


# ---------------------------------------------------------------- the sales list
def test_the_sales_list_filters_by_range_and_product(data, client):
    client.force_login(data.manager)
    other = data.product("TEA")
    with on(TODAY):
        data.stocked(other, 5)
        tea = data.sell(other, 1)

    def receipts(**params):
        response = client.get(reverse("sale-list"), params)
        return [sale.receipt_number for sale in response.context["page"]]

    assert len(receipts()) == 7
    assert len(receipts(**{"from": str(ago(2)), "to": str(ago(1))})) == 2
    assert receipts(product=other.id) == [tea.receipt_number]
    assert len(receipts(product=data.milk.id, **{"from": str(ago(0))})) == 1
    assert len(receipts(product="abc", **{"from": "never"})) == 7


# ---------------------------------------------------------------- charts and figures
def test_bars_with_negative_and_missing_values():
    chart = charts.bars("t", [("up", "10", "10", None, "-"), ("down", "-5", "-5", None, "-"),
                              ("none", None, "-", None, "-")])
    up, down = chart["marks"]
    assert up["x"] == chart["zero"] and down["x"] + down["width"] == pytest.approx(chart["zero"], abs=0.2)
    assert down["width"] == pytest.approx(up["width"] / 2, abs=0.2)
    assert charts.bars("t", [("none", None, "-", None, "-")]) is None


def test_bars_of_zeros_and_a_line_of_one_point():
    assert charts.bars("t", [("a", "0", "0", "0", "0")])["marks"][0]["width"] == 0
    assert charts.line("t", [("a", "1", "1")]) is None
    flat = charts.line("t", [("a", "0", "0"), ("b", "0", "0")])
    assert len(flat["points"]) == 2


@pytest.mark.parametrize("value, unit, text", [
    ("1234.50", "money", "1,234.50"), ("3.000", "quantity", "3"), ("1500.250", "quantity", "1,500.25"),
    (None, "money", "-"), (1200, "count", "1,200"), ("1.3148", "cost", "1.3148"),
])
def test_figures_are_shown_for_people(value, unit, text):
    assert display.shown(value, unit) == text


def test_changes_are_shown_with_their_reason():
    assert display.change_text({"change": "2.00", "change_pct": "25.00"}, "money") == "+25.00%"
    assert display.change_text({"change": "-1.20", "change_pct": None}, "percent") == "-1.20 points"
    text = display.change_text(
        {"change": None, "change_pct": None, "change_note": "the earlier value is zero"}, "money"
    )
    assert text == "No change given: the earlier value is zero"


def test_no_currency_leaves_no_empty_sentence(data, client, settings):
    client.force_login(data.manager)
    settings.CURRENCY = ""
    with on(TODAY):
        page = html(client, *address("sales_summary"))
    assert "Amounts in" not in page
    settings.CURRENCY = "INR"
    with on(TODAY):
        assert "Amounts in INR." in html(client, *address("sales_summary"))


def test_filters_show_names(data, client):
    client.force_login(data.manager)
    with on(TODAY):
        page = html(client, *address("buy_history", product=data.milk.id))
    assert f"Product = {data.milk.name}" in page


@pytest.mark.parametrize("params", [
    {"question": "basket_pairs", "product": "999999", "period": "last_30_days"},
    {"question": "sales_top", "period": "forever"},
    {"question": "buy_history", "product": "999999"},
])
def test_a_question_that_fails_says_so_in_the_result_area(data, client, params):
    client.force_login(data.manager)
    with on(TODAY):
        page = html(client, reverse("analytics"), params)
    assert 'class="message error"' in page
    assert "could not be answered" in page
    assert "How this was worked out" not in page

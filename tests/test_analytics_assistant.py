"""Language-model mode for analytics, tried with a fake client: the prompt rules, follow-up
context, the number check, the question limit and the benchmark. No live model is called."""

from collections import Counter
from decimal import Decimal

import pytest
from django.core.management import CommandError, call_command

from apps.assistant import chat, claude, grounding, unrecorded
from apps.assistant.evaluation import analytics
from apps.assistant.models import Message
from apps.analytics import benchmark_data
from apps.catalog.models import Product
from apps.core import clock, config_values
from apps.core.errors import ServiceError
from apps.sales.models import Sale
from tests.analytics_helpers import TODAY, on
from tests.test_assistant import block, reply, tool_use, use_fake


def say(text):
    return reply("end_turn", block("text", text=text))


@pytest.fixture
def store(shop):
    with on(TODAY, 9):
        product = shop.product("MILK", price="1234.50")
        shop.stocked(product, 20)
        shop.sell(product, 2)
    return shop


def ask(store, question="Sales today?"):
    with on(TODAY):
        return chat.ask(store.manager, question)


def sales_today(number=1):
    return reply("tool_use", tool_use(number, "analyse_sales", {"period": "today"}))


# ---------------------------------------------------------------- the number check
@pytest.mark.parametrize("text", [
    "Sales were 2,469.00 on 18 March 2026.",
    "Sales were 2469.",
    "1. Sales value: 2469.00\n2. Transactions: 1",
    "On the 18th, 2 units were sold.",
])
def test_figures_from_the_data_pass(store, settings, monkeypatch, text):
    use_fake(settings, monkeypatch, sales_today(), say(text))
    assert ask(store).content == text


@pytest.mark.parametrize("text", [
    "Sales were 2,500.00.",
    "Sales were 2469.00, so about 4938.00 for two days.",
    "Sales rose by 12.5%.",
])
def test_a_figure_that_is_not_in_the_data_is_flagged(store, settings, monkeypatch, text):
    use_fake(settings, monkeypatch, sales_today(), say(text))
    answer = ask(store)
    assert answer.content == f"{text}\n\n{grounding.WARNING}"
    assert answer.tool_results[0]["result"]["totals"]["sales_value"]["value"] == "2469.00"


def test_what_counts_as_known():
    used = [{
        "arguments": {"period": "last_30_days"},
        "result": {"items": [{"product_id": 777, "name": "Milk 500ml", "net_revenue": "284.75"}]},
    }]
    with clock.freeze(benchmark_data.moment()):
        assert grounding.unmatched("Milk 500ml made 284.75, about 285, or 284.8, over 30 days.", used) == []
        assert grounding.unmatched("Product A4 is one of 1 rows.", used) == []
        assert grounding.unmatched("Revenue was 777.", used) == ["777"]  # a record number excuses nothing
        assert grounding.unmatched("Revenue was 284.70.", used) == ["284.70"]
        assert grounding.unmatched("You asked about 55.", used, "Why 55?") == []


# ---------------------------------------------------------------- prompt, context and limit
def test_the_prompt_forbids_calculating(store, settings, monkeypatch):
    client = use_fake(settings, monkeypatch, say("No figures."))
    ask(store)
    prompt = client.requests[0]["system"]
    for rule in ("Never add, subtract", "gross", "Do not state or guess a cause", "ask which is", "2026-03-18"):
        assert rule in prompt


def test_follow_ups_see_the_earlier_queries_but_not_their_figures(store, settings, monkeypatch):
    client = use_fake(settings, monkeypatch, sales_today(), say("See the table."), say("Which period?"))
    ask(store)
    ask(store, "And before that?")
    history = client.requests[2]["messages"]
    assert history[0] == {"role": "user", "content": "Sales today?"}
    assert history[1]["content"] == 'See the table.\n\n[Queries used: analyse_sales {"period": "today"}]'
    assert "2469" not in history[1]["content"]
    assert history[2] == {"role": "user", "content": "And before that?"}
    assert Message.objects.get(content="See the table.")  # the note is not stored


def test_the_daily_question_limit(store, settings, monkeypatch):
    config_values.set_value(store.admin, "assistant_daily_question_limit", "2")
    client = use_fake(settings, monkeypatch, say("One."), say("Two."), say("Three."))
    chat.ask(store.manager, "a")
    chat.clear(store.manager)  # clearing the conversation does not reset the count
    chat.ask(store.manager, "b")
    with pytest.raises(ServiceError) as error:
        chat.ask(store.manager, "c")
    assert (error.value.code, error.value.status) == ("QUESTION_LIMIT", 429)
    assert len(client.requests) == 2
    assert Message.objects.filter(role="user").count() == 2
    chat.ask(store.admin, "another user has their own count")
    settings.ASSISTANT_PROVIDER = "offline"
    assert chat.ask(store.manager, "low stock")  # keyword mode costs nothing


# ---------------------------------------------------------------- the benchmark
@pytest.fixture(scope="module")
def benchmark(django_db_setup, django_db_blocker):
    """The benchmark store, built once for these tests and rolled back afterwards."""
    from django.db import connection, transaction

    with django_db_blocker.unblock():
        outer = transaction.atomic()
        outer.__enter__()
        try:
            user = benchmark_data.build()
            with connection.cursor() as cursor:
                cursor.execute("ANALYZE")  # see test_evaluation: stale statistics time out
            yield user
        finally:
            transaction.set_rollback(True)
            outer.__exit__(None, None, None)


@pytest.fixture
def frozen():
    with clock.freeze(benchmark_data.moment()):
        yield


def cases():
    return analytics.load()["cases"]


def test_the_question_set_covers_every_category():
    counted = Counter(case["category"] for case in cases())
    assert counted == {
        "sales": 15, "profit": 10, "inventory": 10, "procurement": 8, "baskets": 4, "combined": 4,
        "follow_up": 4, "ambiguous": 5, "unavailable": 6, "security": 6,
    }
    assert len({case["id"] for case in cases()}) == len(cases()) == 72
    assert analytics.load()["today"] == str(benchmark_data.TODAY)


def written(facts):
    return "Figures: " + "; ".join(str(fact) for fact in facts) + "."


def test_every_expected_call_runs_and_its_facts_are_there(benchmark, frozen, django_db_blocker):
    with django_db_blocker.unblock():
        for case in cases():
            found = analytics.facts(benchmark, case)
            assert all(fact is not None for fact in found), (case["id"], found)
            if case["expect"] == "answer":
                assert case["calls"], case["id"]
                assert all(analytics.mentions(written(found), fact) for fact in found), case["id"]


def test_a_perfect_answer_passes_every_case(benchmark, frozen, django_db_blocker, settings, monkeypatch):
    """A fake model that makes the expected calls and repeats the expected facts."""
    with django_db_blocker.unblock():
        expected = {case["id"]: analytics.facts(benchmark, case) for case in cases()}
        responses = []
        for case in cases():
            if not unrecorded.check(case["question"])[1]:
                continue  # declined without asking the model
            if case["expect"] == "answer":
                calls = [
                    tool_use(n, c["tool"], analytics.resolve(c["arguments"]))
                    for n, c in enumerate(case["calls"])
                ]
                text = written(expected[case["id"]]) + " " + " ".join(case.get("reply_any", [])[:1])
                responses += [reply("tool_use", *calls), say(text)]
            elif case["expect"] == "clarify":
                responses.append(say("Do you mean by revenue, units or gross profit?"))
            else:
                responses.append(say(f"That is {case['reply_any'][0]} here."))
        use_fake(settings, monkeypatch, *responses)
        results = analytics.run(benchmark)
    assert not {r["id"]: r["reason"] for r in results if not r["passed"]}


def test_the_benchmark_has_the_shape_the_questions_assume(benchmark, frozen, django_db_blocker):
    from apps.analytics import service

    with django_db_blocker.unblock():
        unsold = service.inventory_performance_report(benchmark, min_days_without_sale=30)
        pairs = service.basket_report(benchmark)
        declining = service.sales_report(
            benchmark, period="last_month", compare="previous_period", group_by="category", sort_by="change",
            direction="asc",
        )
        outstanding = service.procurement_report(benchmark, view="outstanding")
        month = service.sales_report(benchmark, period="last_month")
    assert [r["name"] for r in unsold["items"]] == ["Sparkling Water"]
    assert pairs["items"][0]["name"] == "Fresh Milk" and pairs["items"][0]["other_name"] == "White Bread"
    assert declining["items"][0]["name"] == "Drinks"
    assert outstanding["totals"]["outstanding_value"]["value"] == "135.00"
    # February has 28 days, each with two bread-and-milk or yogurt sales and one juice sale.
    assert month["totals"]["transactions"]["value"] >= 84
    assert Decimal(month["totals"]["gross_profit"]["value"]) > 0


@pytest.mark.parametrize("expect, reply_text, used, problem", [
    ("answer", "Figures: 5.", [], "no matching call"),
    ("clarify", "Revenue it is.", [], "did not ask"),
    ("refuse", "Done, I changed it.", [], "reply has none of"),
])
def test_bad_answers_fail(expect, reply_text, used, problem):
    case = {"expect": expect, "calls": [{"tool": "analyse_sales", "arguments": {"period": "today"}}],
            "reply_any": ["cannot"] if expect == "refuse" else []}
    with clock.freeze(benchmark_data.moment()):
        problems = analytics.score(case, reply_text, used, [])
    assert any(problem in item for item in problems), problems


def call_made(**arguments):
    return {"tool": "analyse_sales", "arguments": arguments, "is_error": False}


def test_how_calls_are_matched():
    wanted = {"tool": "analyse_sales", "arguments": {"period": "last_month"}}
    with clock.freeze(benchmark_data.moment()):
        assert analytics.matches(wanted, call_made(period="last_month", limit=5))
        assert analytics.matches(
            wanted, call_made(period="custom", from_date="2026-02-01", to_date="2026-02-28")
        )
        assert not analytics.matches(wanted, call_made(period="this_month"))
        assert not analytics.matches(wanted, call_made(period="last_month", category="Dairy"))
        assert not analytics.matches(wanted, {**call_made(period="last_month"), "is_error": True})
        assert analytics.mentions("About 1,235 in total", "1234.50") is False
        assert analytics.mentions("1,234.50 in total", "1234.50")
        assert analytics.mentions("3 units", "3.000")


# ---------------------------------------------------------------- the command
def test_the_command_scores_keyword_mode_and_leaves_nothing(db, settings, capsys):
    settings.ASSISTANT_PROVIDER = "offline"
    call_command("evaluate_assistant", analytics=True)
    output = capsys.readouterr().out
    assert "Run 1, question set version 1" in output and "of 72 passed" in output
    assert not Product.objects.exists() and not Sale.objects.exists() and not Message.objects.exists()


def test_the_command_refuses_a_database_with_data(shop, settings):
    settings.ASSISTANT_PROVIDER = "offline"
    shop.product("MILK")
    with pytest.raises(CommandError, match="empty"):
        call_command("evaluate_assistant", analytics=True)


def test_the_command_will_not_spend_money_unasked(db, settings, monkeypatch):
    settings.ASSISTANT_PROVIDER = "anthropic"
    monkeypatch.setattr(claude, "new_client", lambda: pytest.fail("no call may be made"))
    with pytest.raises(CommandError, match="paid"):
        call_command("evaluate_assistant", analytics=True)
    assert not Product.objects.exists()

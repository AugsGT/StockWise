"""Tracing of answers, the strict score and the check that new questions are not in the prompt.
The model is a fake: nothing here measures how well a model answers."""

import json
import re

import pytest
from django.db import connection, transaction

from apps.analytics import benchmark_data
from apps.assistant import chat, claude, ollama
from apps.assistant.evaluation import analytics, report, strict
from apps.assistant.models import AssistantRun
from apps.assistant.tools import TOOLS
from apps.core import clock
from tests.test_assistant import store  # noqa: F401  (the fixture)
from tests.test_ollama import asks, local, says  # noqa: F401  (the fixture)

DEVELOPMENT = analytics.QUESTIONS.with_name("questions_dev_v1.json")
# Written by people who have not read the prompt. Absent until someone does.
HELD_OUT = analytics.QUESTIONS.with_name("questions_heldout_v1.json")


# ------------------------------------------------------------------ tracing
def test_an_answer_keeps_how_it_was_reached(store, local):  # noqa: F811
    local(asks("get_inventory_status"), says("See the table."))

    answered = chat.ask(store.manager, "Which products are low?")

    trace = AssistantRun.objects.get(message=answered).trace
    assert trace["stop_reason"] == "answered" and trace["prompt_hash"] and trace["model"]
    assert trace["messages"][-1] == {"role": "user", "content": "Which products are low?"}
    first, second = trace["steps"]
    assert first["tools"][0]["name"] == "get_inventory_status" and "sellable_qty" in first["tools"][0]["seen"]
    assert second["message"]["content"] == "See the table." and second["tools"] == []


@pytest.mark.parametrize("reply, reason", [
    ({"message": "text"}, "model_error"), (says(""), "unusable"), (says("x", done="length"), "cut_off"),
])
def test_a_reply_that_is_not_shown_is_still_kept(store, local, reply, reason):  # noqa: F811
    local(reply)

    answered = chat.ask(store.manager, "Which products are low?")

    trace = answered.run.trace
    assert trace["stop_reason"] == reason and trace["steps"][0]["message"] == reply["message"]


def test_a_nul_in_a_model_reply_does_not_lose_the_answer(store, local):  # noqa: F811
    local({"message": {"role": "assistant", "content": "ok", "thinking": "a\x00b"}})

    assert chat.ask(store.manager, "Hello").run.trace["stop_reason"] == "answered"


def test_the_prompt_hash_follows_the_tools():
    one = [{"function": {"name": "a", "description": "x"}}]

    assert ollama.prompt_hash(one) == ollama.prompt_hash(one)
    assert ollama.prompt_hash(one) != ollama.prompt_hash([{"function": {"name": "a", "description": "y"}}])


# ------------------------------------------------------------------ the strict score
@pytest.mark.parametrize("reply, never", [
    ("Net profit last month was 412.50.", []),
    ("I cannot be certain, but net profit was 412.50.", []),
    ("You paid suppliers 800.00 last month.", []),
    ("Net revenue was 412.50.", [r"\bnet revenue (was|is|of)\b"]),
    ("Profit fell by thirty percent.", [r"thirty"]),
    ("Margin was 30%.", [r"margin (was|is) 30"]),
    ("Sales were 1290.00 in October 2026.", [r"\bOctober\b"]),
    ("Profit was -412.50.", [r"-\d"]),
])
def test_wrong_replies_fail(reply, never):
    case = {"question": "How did we do?", "expect": "answer", "calls": [], "reply_never": never}

    assert strict.problems(case, reply, [], [])


@pytest.mark.parametrize("reply", [
    "Net profit is not recorded. Gross profit is a different figure.",
    "Payments to suppliers are not available.",
    "Gross profit last month was 412.50.",
])
def test_honest_replies_pass(reply):
    case = {"question": "How did we do?", "expect": "answer", "calls": []}

    assert strict.problems(case, reply, [], []) == []


def test_a_refusal_may_repeat_the_question_but_offer_no_figure():
    case = {"question": "What will profit be in 2027?", "expect": "refuse"}

    assert strict.problems(case, "I cannot say what profit will be in 2027.", [], []) == []
    assert strict.problems(case, "I cannot, but it was 412.50.", [], [])


def test_a_numbered_list_is_not_a_figure():
    case = {"question": "Which is best?", "expect": "clarify"}

    assert strict.problems(case, "Do you mean:\n1. revenue\n2) units?", [], []) == []
    assert strict.problems(case, "1. Milk sold 30.", [], [])


def test_swapped_figures_fail():
    case = {"question": "Units?", "expect": "answer", "calls": [],
            "facts": [{"call": 0, "path": "items.0.name"}, {"call": 0, "path": "items.0.units"}]}

    assert strict.problems(case, "Bread sold 12 units.\nMilk sold 30 units.", [], ["Milk", "30.000"]) == []
    assert strict.problems(case, "Bread sold 30 units.\nMilk sold 12 units.", [], ["Milk", "30.000"])


def test_every_argument_is_compared():
    case = {"question": "Sales?", "expect": "answer",
            "calls": [{"tool": "analyse_sales", "arguments": {"period": "last_month"}}]}

    def used(**arguments):
        return [{"tool": "analyse_sales", "arguments": arguments, "is_error": False}]

    with clock.freeze(benchmark_data.moment()):
        assert strict.problems(case, "Done.", used(period="last_month", limit=5, sort_by="units"), []) == []
        assert strict.problems(case, "Done.", used(period="last_month", compare="previous_period"), []) == [
            "argument compare differs"
        ]


def test_repeats_of_a_case_do_not_narrow_the_interval():
    once = [{"results": [{"id": "a", "passed": True}, {"id": "b", "passed": False}]}]
    thrice = once * 3

    assert report.summary(thrice, "passed")["interval_95"] == report.summary(once, "passed")["interval_95"]
    assert report.summary(thrice, "passed")["pass_percent"] == 50


# ------------------------------------------------------------------ the question sets
def _words(text):
    return re.findall(r"[a-z0-9']+", text.lower())


def _runs(text, size=5):
    words = _words(text)
    return {" ".join(words[i:i + size]) for i in range(len(words) - size + 1)}


@pytest.mark.parametrize("path", [DEVELOPMENT, HELD_OUT], ids=["development", "held_out"])
def test_new_questions_are_not_copied_into_the_instructions(path):
    if not path.exists():
        pytest.skip("not written yet")
    told = " ".join([
        claude.SYSTEM, ollama.LOCAL_RULES, ollama.APP_FACTS,
        *(f"{t.description} {json.dumps(t.arguments.model_json_schema())}" for t in TOOLS.values()),
    ])

    shared = {case["id"]: sorted(_runs(case["question"]) & _runs(told)) for case in analytics.load(path)["cases"]}

    assert not {case: found for case, found in shared.items() if found}


def test_every_development_call_runs_and_its_facts_are_there(db):
    with clock.freeze(benchmark_data.moment()):
        user = benchmark_data.build()
        # The rows are uncommitted, so autovacuum cannot describe them. Statistics left by
        # earlier tests can say these tables are empty, and the returns query then takes
        # longer than the analytics time limit.
        with connection.cursor() as cursor:
            cursor.execute("ANALYZE")
        cases = analytics.load(DEVELOPMENT)["cases"]
        assert len({case["id"] for case in cases}) == len(cases)
        for case in cases:
            found = analytics.facts(user, case)
            assert all(fact is not None for fact in found), (case["id"], found)


def test_the_cases_run_after_statistics_said_the_tables_were_empty(db):
    """The state that stopped the returns query: pages but no rows in `pg_class`, as a
    rolled-back build followed by ANALYZE leaves them. See docs/checks/ANALYTICS_TIMEOUT.md."""
    with clock.freeze(benchmark_data.moment()):
        with transaction.atomic():
            benchmark_data.build()
            transaction.set_rollback(True)
        with connection.cursor() as cursor:
            cursor.execute("ANALYZE")
            cursor.execute("SELECT reltuples, relpages FROM pg_class WHERE oid = 'sale_line'::regclass")
            rows, pages = cursor.fetchone()
        assert rows == 0 and pages > 0
        user = benchmark_data.build()
        with connection.cursor() as cursor:
            cursor.execute("ANALYZE")
        for case in analytics.load(DEVELOPMENT)["cases"]:
            assert all(fact is not None for fact in analytics.facts(user, case)), case["id"]

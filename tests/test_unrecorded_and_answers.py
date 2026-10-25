"""The guard for unrecorded things and the answers written by code. The model is a fake."""

import pytest

from apps.assistant import chat, unrecorded
from tests.test_assistant import store  # noqa: F401  (the fixture)
from tests.test_ollama import asks, local, says  # noqa: F401  (the fixture)


@pytest.mark.parametrize("question", [
    "How much net income did the shop make?",
    "What's the bottom line for May?",
    "Have we paid the vendor yet?",
    "How much do we owe Fresh Co?",
    "Show me the cash flow.",
    "Who are our top customers?",
    "Forecast the profit for next quarter.",
])
def test_unrecorded_things_are_declined(question):
    said, ask_model = unrecorded.check(question)

    assert said and not ask_model and not any(character.isdigit() for character in said)


@pytest.mark.parametrize("question", [
    "What was our gross profit last month?",
    "What did we pay per unit for milk?",
    "How many items did customers return?",
    "What do customers buy together?",
    "Which supplier delivered the most?",
    "Forecast demand for bread next week.",
    "What did we make before expenses?",
])
def test_recorded_things_are_not_blocked(question):
    assert unrecorded.check(question) == (None, True)


def test_the_model_is_not_asked_about_an_unrecorded_thing(store, local):  # noqa: F811
    client = local(says("It was 500."))

    answered = chat.ask(store.manager, "What was our net profit?")

    assert "not recorded" in answered.content and "500" not in answered.content
    assert answered.run.trace["stop_reason"] == "not_recorded" and not answered.tool_results


def test_the_other_part_of_a_question_is_still_answered(store, local):  # noqa: F811
    local(says("See the table."))

    reply = chat.ask(store.manager, "Show net profit and current stock.").content

    assert reply.startswith("Net profit") and reply.endswith("See the table.")


def test_money_figures_and_their_names_are_written_by_code(store, local):  # noqa: F811
    local(asks("analyse_sales", {"period": "this_month"}), says("Net profit was 999."))

    answered = chat.ask(store.manager, "How did we do this month?")

    assert "Gross profit: " in answered.content and "Sales, " in answered.content
    assert "999" not in answered.content and "Net profit" not in answered.content
    assert answered.run.trace["steps"][-1]["message"]["content"] == "Net profit was 999."


def test_a_why_question_is_not_given_a_cause(store, local):  # noqa: F811
    local(asks("analyse_sales", {"period": "this_month"}), says("Because of rain."))

    reply = chat.ask(store.manager, "Why are takings like this?").content

    assert reply.endswith("The records show what happened, not why.") and "rain" not in reply


def test_only_the_figures_asked_about_are_written(store, local):  # noqa: F811
    local(asks("analyse_sales", {"period": "this_month"}), says("Done."))

    reply = chat.ask(store.manager, "What was our gross margin this month?").content

    assert "Gross margin %" in reply and "Gross profit" in reply
    assert "Transactions" not in reply and "Refunds" not in reply

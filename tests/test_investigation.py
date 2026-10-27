"""The investigation controller and the model intake. The model here is a fake."""

import json

import pytest
from django.urls import reverse

from apps.assistant import chat, investigation, planner
from apps.assistant.models import AssistantRun, PendingAction
from apps.assistant.runner import run_tool
from apps.procurement.models import PurchaseOrder
from tests.test_shortage import order_for, selling


def model(intent="shortage", product="", checks=()):
    content = json.dumps({"intent": intent, "product": product, "checks": list(checks)})
    return lambda question: {"message": {"content": content}}


def caller(user, broken=()):
    def call(name, arguments):
        if name in broken:
            return {"code": "INTERNAL_ERROR", "message": "The tool failed. Nothing was changed."}, True
        return run_tool(user, name, arguments, "assistant")

    return call


def ask(user, question, client=None, broken=()):
    trace = {}
    reply = investigation.handle(user, question, caller(user, broken), client is not None, trace, client=client)
    return reply, trace.get("investigation"), trace


def tools(report):
    return [step["tool"] for step in report["steps"]]


def test_patterns_need_no_model():
    def never(question):
        raise AssertionError("the model was asked")

    intake = planner.understand("Why is Fresh Milk running low?", True, client=never)
    assert intake == {"name": "Fresh Milk", "checks": [], "by": "patterns"}


def test_a_question_without_shortage_words_is_not_sent_to_the_model():
    def never(question):
        raise AssertionError("the model was asked")

    assert planner.understand("What were sales last week?", True, client=never) is None


@pytest.mark.parametrize("reply", [
    model(intent="other"), model(product=""), model(product="Golden Syrup"),
    lambda q: {"message": {"content": "not json"}}, lambda q: {"message": {"content": "[1]"}},
])
def test_an_unusable_model_answer_leaves_the_question_alone(reply):
    assert planner.understand("We are nearly out of milk", True, client=reply) is None


def test_the_model_cannot_add_unknown_checks():
    intake = planner.understand(
        "We are nearly out of milk", True, client=model(product="milk", checks=["delete", "expiry"])
    )
    assert intake == {"name": "milk", "checks": ["expiry"], "by": "model"}


@pytest.mark.parametrize(("question", "days", "changed"), [
    ("Why is milk low?", 14, False), ("... over the last 3 weeks", 21, False), ("in the past 90 days", 45, True),
])
def test_the_period_is_worked_out_by_code(question, days, changed):
    found, note = planner.window_days(question)
    assert found == days and bool(note) == changed


def test_only_the_core_step_when_nothing_calls_for_more(shop):
    selling(shop, name="Fresh Milk", reorder_point="50", safety_stock="60")
    _, report, _ = ask(shop.manager, "Why is Fresh Milk running low?")
    assert report["status"] == "COMPLETE" and tools(report) == ["investigate_shortage"]
    known = {entry["id"] for entry in report["evidence"]}
    assert all(set(finding["evidence"]) <= known for finding in report["findings"])
    assert {f["code"]: f["verdict"] for f in report["findings"]}["INCOMING_INSUFFICIENT"] == "SUPPORTED"


def test_an_overdue_order_leads_to_the_supplier_check(shop):
    product, _ = selling(shop, name="Fresh Milk", reorder_point="50", safety_stock="60")
    order_for(shop, product, qty="500", expected_ago=5)
    _, report, _ = ask(shop.manager, "Why is Fresh Milk running low?")
    assert tools(report) == ["investigate_shortage", "get_supplier_delivery_history"]
    found = {f["code"]: f["verdict"] for f in report["findings"]}
    assert found["SUPPLIER_DELAYS"] == "CANNOT_TELL" and found["INCOMING_INSUFFICIENT"] == "CONTRADICTED"


def test_checks_the_question_asks_for(shop):
    selling(shop, name="Fresh Milk", reorder_point="50")
    _, report, _ = ask(
        shop.manager, "We are nearly out of fresh milk. Anything expiring, and what is the forecast?",
        client=model(product="fresh milk"),
    )
    assert report["intake"]["by"] == "model" and report["status"] == "COMPLETE"
    assert tools(report) == ["investigate_shortage", "get_expiry_risk", "get_demand_forecast"]
    assert any(entry["measure"] == "forecast_total" for entry in report["evidence"])


def test_a_failed_follow_up_makes_it_incomplete(shop):
    selling(shop, name="Fresh Milk", reorder_point="50")
    reply, report, _ = ask(
        shop.manager, "Why is Fresh Milk running low? Anything expiring?", broken={"get_expiry_risk"}
    )
    assert report["status"] == "INCOMPLETE" and "incomplete" in reply
    assert any("expiry check gave no result" in text for text in report["missing"])
    assert not any(f["code"] == "EXPIRY_RISK" for f in report["findings"])


def test_a_failed_core_step_gives_no_findings(shop):
    selling(shop, name="Fresh Milk")
    reply, report, _ = ask(shop.manager, "Why is Fresh Milk running low?", broken={"investigate_shortage"})
    assert report["status"] == "FAILED" and report["findings"] == [] and "failed" in reply


def test_no_follow_up_starts_after_the_deadline(shop, settings):
    settings.ASSISTANT_DEADLINE = -1
    selling(shop, name="Fresh Milk", reorder_point="50")
    _, report, _ = ask(shop.manager, "Why is Fresh Milk running low? Anything expiring?")
    assert report["status"] == "INCOMPLETE" and tools(report) == ["investigate_shortage"]


def test_an_unknown_product_is_asked_about(shop):
    reply, report, trace = ask(shop.manager, "Why is Mango Chutney running low?")
    assert report["status"] == "NEEDS_CLARIFICATION" and "No product matches" in reply
    assert trace["stop_reason"] == "unknown_product"


def test_a_plural_finds_the_product(shop):
    shop.product("BAN", name="Banana")
    _, report, _ = ask(shop.manager, "Why are the bananas out of stock?")
    assert report["product"]["name"] == "Banana"


def test_a_cashier_gets_no_figures(shop):
    selling(shop, name="Fresh Milk")
    _, report, _ = ask(shop.cashier, "Why is Fresh Milk running low?")
    assert report["status"] == "FAILED" and report["evidence"] == []


def test_the_report_is_shown_and_the_proposal_still_needs_confirmation(shop, client, settings):
    settings.ASSISTANT_PROVIDER = "offline"
    product, _ = selling(shop, name="Fresh Milk", reorder_point="50", safety_stock="60")
    client.force_login(shop.manager)
    client.post(reverse("assistant"), {"action": "ask", "question": "Why is Fresh Milk running low?"})
    assert AssistantRun.objects.get().trace["investigation"]["status"] == "COMPLETE"
    page = client.get(reverse("assistant")).content.decode()
    assert "Investigation complete" in page and "What was read" in page and "Propose draft order" in page
    assert not PendingAction.objects.exists()
    client.post(reverse("product-shortage", args=[product.id]))
    assert PendingAction.objects.count() == 1 and PurchaseOrder.objects.count() == 0


def test_a_model_outage_during_intake_does_not_break_the_assistant(shop, settings, monkeypatch):
    settings.ASSISTANT_PROVIDER = "ollama"
    settings.OLLAMA_BASE_URL = "http://127.0.0.1:9"
    reply, used = chat.respond(shop.manager, "We are nearly out of milk")
    assert "not available" in reply and used == []

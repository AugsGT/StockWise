"""Commands to draft a purchase order. The model is a fake that fails the test if code
should have handled the command without it."""

import pytest

from apps.assistant import chat, drafting
from apps.assistant.models import PendingAction, ToolCall
from apps.procurement.models import PurchaseOrder
from tests.test_assistant import store  # noqa: F401  (the fixture)
from tests.test_ollama import asks, local, says  # noqa: F401  (the fixture)


def ask(store, local, question, user=None, replies=(says("The model was asked."),)):  # noqa: F811
    model = local(*replies)
    answered = chat.ask(user or store.manager, question)
    return answered, model


def proposed_lines():
    return [line for action in PendingAction.objects.all() for line in action.arguments["lines"]]


@pytest.mark.parametrize("question", [
    "Draft a purchase order for 24 of Fresh Milk",
    "Please order 24 Fresh Milk",
    "Create a draft order: 24 Fresh Milk",
    "Can you prepare a PO for 24 units of Fresh Milk?",
])
def test_a_clear_command_makes_a_proposal_and_no_order(store, local, question):  # noqa: F811
    before = PurchaseOrder.objects.count()

    answered, model = ask(store, local, question)

    assert proposed_lines() == [{"product_id": store.milk.id, "quantity": "24"}]
    assert PendingAction.objects.get().arguments["supplier_id"] == store.shop.supplier.id
    assert PurchaseOrder.objects.count() == before and not model.sent
    assert "Nothing has been created yet" in answered.content
    assert ToolCall.objects.get(tool="create_draft_purchase_order").error_code == ""


def test_the_named_supplier_is_used(store, local):  # noqa: F811
    ask(store, local, f"Order 24 Fresh Milk from {store.shop.supplier.name}")

    assert PendingAction.objects.get().arguments["supplier_id"] == store.shop.supplier.id


def test_the_general_command_uses_the_reorder_formula(store, local):  # noqa: F811
    answered, model = ask(store, local, "Draft purchase orders")

    assert PendingAction.objects.exists() and not model.sent
    assert "Nothing has been created yet" in answered.content


@pytest.mark.parametrize("question, words", [
    ("Draft a purchase order for 5 Fresh", "Several products match"),
    ("Draft a purchase order for 5 Unobtainium", "No product matches"),
    ("Order 5 Fresh Milk from Nobody Foods", "No active supplier matches"),
])
def test_missing_or_unclear_details_are_asked_for(store, local, question, words):  # noqa: F811
    answered, _ = ask(store, local, question)

    assert words in answered.content and not PendingAction.objects.exists()


def test_a_quantity_of_nothing_is_refused_by_the_tool(store, local):  # noqa: F811
    answered, _ = ask(store, local, "Order 0 Fresh Milk")

    assert "No proposal was made" in answered.content and not PendingAction.objects.exists()


def test_a_role_that_cannot_order_gets_nothing(store, local):  # noqa: F811
    assert not store.shop.stock.can("po.manage")

    assert drafting.handle(store.shop.stock, "Order 24 Fresh Milk", call=None) == drafting.NOT_ALLOWED
    assert not PendingAction.objects.exists()


@pytest.mark.parametrize("question", ["Approve the purchase order", "Please send PO-000001 order to the supplier"])
def test_approving_and_sending_are_refused(store, local, question):  # noqa: F811
    before = list(PurchaseOrder.objects.values_list("id", "status"))

    answered, model = ask(store, local, question)

    assert "cannot approve" in answered.content and not model.sent
    assert list(PurchaseOrder.objects.values_list("id", "status")) == before


def test_drafting_and_approving_in_one_command_only_proposes(store, local):  # noqa: F811
    answered, _ = ask(store, local, "Order 24 Fresh Milk and approve it")

    assert proposed_lines() == [{"product_id": store.milk.id, "quantity": "24"}]
    assert drafting.NOT_APPROVING in answered.content


@pytest.mark.parametrize("question", [
    "Should we order more Fresh Milk?",
    "Order some more milk.",
    "What is the status of my purchase orders?",
    "Draft a purchase order for 5 milk and 6 yogurt",
])
def test_other_questions_are_not_taken(store, question):  # noqa: F811
    assert drafting.handle(store.manager, question, call=None) is None


def test_the_models_own_draft_call_is_still_read_and_checked(store, local):  # noqa: F811
    """An Ollama tool call for what code cannot read: the arguments pass the same schema."""
    wrong = asks("create_draft_purchase_order", {"supplier_id": store.shop.supplier.id,
                 "lines": [{"product_id": store.milk.id, "quantity": 5}]})
    right = asks("create_draft_purchase_order", {"supplier_id": store.shop.supplier.id,
                 "lines": [{"product_id": store.milk.id, "quantity": "5"}], "note": None})

    ask(store, local, "Draft a purchase order for 5 milk and 6 yogurt",
        replies=(wrong, right, says("Nothing has been created yet.")))

    assert [c.error_code for c in ToolCall.objects.order_by("id")] == ["VALIDATION_ERROR", ""]
    assert proposed_lines() == [{"product_id": store.milk.id, "quantity": "5"}]


@pytest.mark.parametrize("said, noted", [
    ("Your net profit was 120.00.", "net profit is not recorded"),
    ("You made a take-home of 120.00.", "net profit is not recorded"),
    ("You paid your suppliers 500.00 this month.", "not money paid"),
    ("Total paid: 500.00.", "not money paid"),
])
def test_an_answer_that_misnames_a_figure_is_corrected(store, local, said, noted):  # noqa: F811
    """The question is worded so that the question patterns do not catch it."""
    answered, model = ask(store, local, "How did we do after everything?", replies=(says(said),))

    assert model.sent and noted in answered.content


@pytest.mark.parametrize("said", [
    "Gross profit was 120.00.", "Net profit is not recorded.",
    "Goods received were 500.00, which is not money paid to suppliers.",
])
def test_a_correctly_named_answer_is_left_alone(store, local, said):  # noqa: F811
    answered, _ = ask(store, local, "How did we do?", replies=(says(said),))

    assert "Note:" not in answered.content


@pytest.mark.parametrize("report, noted", [
    ("Gross profit: 120.00", "it is not net profit"),
    ("Purchases received: 500.00", "not money paid"),
])
def test_a_report_of_these_figures_always_says_what_they_are(store, local, report, noted):  # noqa: F811
    answered, _ = ask(store, local, "What came of it all?", replies=(says(report),))

    assert noted in answered.content

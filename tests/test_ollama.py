"""The local-model provider. The model and the server are fakes: these tests show how the
application behaves around a model, not how well any model answers."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from django.urls import reverse

from apps.assistant import chat, grounding, ollama
from apps.assistant.models import Message, ToolCall
from tests.test_assistant import INJECTED, store  # noqa: F401  (the fixture)

TOOL = {"name": "get_inventory_status", "description": "Stock.", "input_schema": {"type": "object"}}


def says(text, done="stop"):
    return {"message": {"role": "assistant", "content": text}, "done_reason": done}


def asks(name, arguments=None):
    calls = [{"function": {"name": name, "arguments": arguments or {}}}]
    return {"message": {"role": "assistant", "content": "", "tool_calls": calls}}


class Model:
    """Replies in turn and keeps what it was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent = []

    def __call__(self, messages, tools, timeout):
        self.sent.append(json.loads(json.dumps(messages)))
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


def works(name, arguments):
    return {"total_count": 1, "items": [{"name": "Milk", "sellable_qty": "7"}]}, False


def run(model, call=works, question="How much milk is there?"):
    return ollama.answer(question, [], [TOOL], call, client=model)


# ------------------------------------------------------------------ the loop
def test_a_tool_is_called_and_its_result_reaches_the_model(db):
    model = Model(asks("get_inventory_status", {"limit": 5, "category_id": None}), says("There are 7 of Milk."))
    seen = []

    reply = run(model, lambda name, arguments: seen.append((name, arguments)) or works(name, arguments))

    assert reply == "There are 7 of Milk."
    assert seen == [("get_inventory_status", {"limit": 5})]  # "not given" is not passed as null
    tool_message = model.sent[1][-1]
    assert tool_message["role"] == "tool" and '"sellable_qty":"7"' in tool_message["content"]
    assert "FEFO means first expired" in model.sent[0][0]["content"]


def test_an_invented_figure_is_flagged_and_model_habits_removed(db):
    model = Model(asks("get_inventory_status"), says("Milk (product_id: 12): $7 on hand, $983 expected."))

    reply = run(model)

    assert reply.startswith("Milk: 7 on hand, 983 expected.")
    assert reply.endswith(grounding.WARNING)


def test_a_refused_request_may_be_corrected_once_only(db):
    refused = lambda name, arguments: ({"code": "VALIDATION_ERROR", "message": "Bad arguments."}, True)
    model = Model(asks("get_inventory_status", {"limit": "many"}))

    reply = run(model, refused)

    assert "could not make a valid request" in reply
    assert len(model.sent) == 2


def test_the_number_of_tool_calls_is_limited(db):
    model = Model(asks("get_inventory_status"))

    reply = run(model)

    assert "allowed number" in reply or "limit of" in reply
    assert len(model.sent) <= ollama.MAX_ROUNDS


def test_a_failed_request_is_not_repeated(db):
    calls = []

    def failing(name, arguments):
        calls.append(name)
        return {"code": "INTERNAL_ERROR", "message": "The tool failed."}, True

    reply = run(Model(asks("get_inventory_status")), failing)

    assert calls == ["get_inventory_status"]
    assert "A lookup failed" in reply and "No figures were retrieved: The tool failed." in reply


def test_a_failed_lookup_is_stated_even_if_the_model_does_not_say_so(db):
    failing = lambda name, arguments: ({"code": "INTERNAL_ERROR", "message": "The tool failed."}, True)
    model = Model(asks("get_inventory_status"), says("Everything looks fine."))

    assert "No figures were retrieved: The tool failed." in run(model, failing)


def test_a_proposal_is_always_described_as_not_created(db):
    model = Model(asks("create_draft_purchase_order"), says("I made the order for you."))

    assert "Nothing has been created yet" in run(model)


@pytest.mark.parametrize("reply", [
    {"message": "text"}, {"message": {"tool_calls": ["x"]}},
    {"message": {"tool_calls": [{"function": {"name": "get_inventory_status", "arguments": "{}"}}]}},
])
def test_a_malformed_reply_calls_no_tool(db, reply):
    result = run(Model(reply), lambda *a: pytest.fail("a tool was called"))

    assert "could not be read" in result


@pytest.mark.parametrize("reply", [says(""), says("<tool_call>{}</tool_call>")])
def test_an_empty_or_written_out_tool_call_is_not_shown(db, reply):
    assert "no usable answer" in run(Model(reply))


def test_the_model_failing_is_reported_not_hidden(db):
    down = ollama.OllamaError("Ollama is not running.")

    assert "not available. Ollama is not running." in run(Model(down))
    assert "could not finish" in run(Model(asks("get_inventory_status"), down))


def test_the_time_limit_stops_the_question(db, settings):
    settings.ASSISTANT_DEADLINE = 0

    assert "ran out of time" in run(Model(says("late")))


def test_results_are_cut_for_the_model_and_marked():
    result = {
        "definitions": {"net": "x" * 500}, "truncated": False,
        "items": [{"batch_id": n, "batch_number": f"B{n}", "name": "N" * 100} for n in range(200)],
    }

    text = ollama.for_model(result, 3000)
    seen = json.loads(text)

    assert len(text) <= 3000
    assert seen["truncated"] is True and seen["items_not_shown_to_you"] > 150
    assert "definitions" not in seen and "batch_id" not in seen["items"][0]
    assert len(result["items"]) == 200  # the page still has everything


# ------------------------------------------------------------------ the server
@pytest.fixture
def server(settings):
    """A stand-in for Ollama. Set `server.reply` to (status, body, headers) or a delay."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, body, headers = fake.reply
            time.sleep(fake.delay)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    fake.reply, fake.delay = (200, b'{"models": [{"name": "qwen3.5:4b"}]}', {}), 0
    settings.OLLAMA_BASE_URL = f"http://127.0.0.1:{fake.server_port}"
    settings.ASSISTANT_MODEL = "qwen3.5:4b"
    thread = threading.Thread(target=fake.serve_forever, daemon=True)
    thread.start()
    yield fake
    fake.shutdown()
    fake.server_close()


def test_status_ready_and_model_missing(server, settings):
    assert ollama.status() == (True, "Ready: qwen3.5:4b")
    settings.ASSISTANT_MODEL = "qwen3:4b"
    assert ollama.status() == (False, "The model 'qwen3:4b' is not installed in Ollama.")


@pytest.mark.parametrize("reply,message", [
    ((200, b"not json", {}), "could not be read"),
    ((200, b"[1]", {}), "could not be read"),
    ((500, b"boom", {}), "error 500"),
    ((400, b'{"error": "exceeds the context length"}', {}), "more data than the model can read"),
    ((302, b"", {"Location": "http://example.com/"}), "error 302"),
])
def test_bad_server_replies(server, reply, message):
    server.reply = reply

    ready, text = ollama.status()

    assert not ready and message in text


def test_a_slow_server_times_out(server):
    server.delay = 1

    with pytest.raises(ollama.OllamaError, match="too long"):
        ollama._request("/api/tags", timeout=0.2)


@pytest.mark.parametrize("address", ["http://example.com:11434", "https://localhost:11434", "file:///etc/passwd"])
def test_only_a_local_address_is_used(settings, address):
    settings.OLLAMA_BASE_URL = address

    assert ollama.status() == (False, "OLLAMA_BASE_URL must be an http address on this computer.")


def test_nothing_listening(settings):
    settings.OLLAMA_BASE_URL = "http://127.0.0.1:9"

    assert ollama.status() == (False, "Ollama is not running.")


# ------------------------------------------------------------------ with the application
@pytest.fixture
def local(settings, monkeypatch):
    settings.ASSISTANT_PROVIDER = "ollama"

    def use(*replies):
        model = Model(*replies)
        monkeypatch.setattr(ollama, "_chat", model)
        return model

    return use


def test_a_question_runs_through_permissions_logging_and_storage(store, local):  # noqa: F811
    model = local(asks("get_inventory_status"), says("See the table."))

    answered = chat.ask(store.manager, "Which products are low?")

    assert answered.content == "See the table." and answered.provider == "ollama"
    assert ToolCall.objects.get().tool == "get_inventory_status"
    # A product name written as an instruction arrives only as tool data.
    system, tool = model.sent[1][0], model.sent[1][-1]
    assert INJECTED not in system["content"] and INJECTED in tool["content"]
    assert tool["role"] == "tool"


def test_a_follow_up_receives_the_queries_and_records_not_the_figures(store, local):  # noqa: F811
    local(asks("get_inventory_status", {"only_low_stock": True}), says("Two are low."))
    chat.ask(store.manager, "Which products are low?")
    model = local(says("Understood."))

    chat.ask(store.manager, "Which of those are on order?")

    sent = model.sent[0]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "tool", "assistant", "user"]
    assert sent[2]["tool_calls"][0]["function"] == {
        "name": "get_inventory_status", "arguments": {"only_low_stock": True},
    }
    assert f"product {store.milk.id} Fresh Milk" in sent[3]["content"]
    assert "sellable_qty" not in sent[3]["content"]


def test_earlier_turns_are_limited_in_size(store, local):  # noqa: F811
    for number in range(8):
        Message.objects.create(user=store.manager, role="user", content=f"question {number}", provider="ollama")
        Message.objects.create(user=store.manager, role="assistant", content="x" * 2000, provider="ollama")
    model = local(says("Short."))

    chat.ask(store.manager, "And now?")

    earlier = model.sent[0][1:-1]
    assert 2 <= len(earlier) < 8 and earlier[0]["role"] == "user"
    assert sum(len(m["content"]) for m in earlier) <= chat.HISTORY_CHARS


def test_the_page_says_when_the_model_is_unavailable(store, client, settings):  # noqa: F811
    settings.ASSISTANT_PROVIDER = "ollama"
    settings.OLLAMA_BASE_URL = "http://127.0.0.1:9"
    client.force_login(store.manager)

    page = client.get(reverse("assistant")).content.decode()

    assert "Local language model" in page and "not available. Ollama is not running." in page
    assert "Keyword mode" not in page


def test_no_silent_fall_back_to_keyword_mode(store, settings):  # noqa: F811
    settings.ASSISTANT_PROVIDER = "ollama"
    settings.OLLAMA_BASE_URL = "http://127.0.0.1:9"

    answered = chat.ask(store.manager, "What should I reorder?")

    assert "not available" in answered.content and answered.tool_results == []

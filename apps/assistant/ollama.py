"""Local language-model mode: a tool-use loop with an Ollama server on this computer.

The model only chooses tools and words the answer. Every tool call goes through the same
permission checks and services as the rest of the application. Nothing leaves the
computer: an address that is not local is refused.
"""

import hashlib
import json
import logging
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from django.conf import settings

from apps.assistant import answers, claude, grounding
from apps.core import clock

logger = logging.getLogger("store.assistant")

MAX_TOOL_CALLS = 8
MAX_ROUNDS = 6
MAX_ANSWER_TOKENS = 1500
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

# What the model is given of each tool result. The page shows the full result.
ROWS_PER_LIST = 40
CHARS_PER_RESULT = 12000
CHARS_PER_QUESTION = 18000
SMALLEST_RESULT = 2000

# Fixed facts about how this application works, from docs/design/WORKFLOW_SPECIFICATION.md.
APP_FACTS = """How this application works (answer such questions from this text, without tools):
- FEFO means first expired, first out. A sale takes stock from the batch with the earliest
  expiry date first; batches without an expiry date go last; then the oldest receipt goes
  first. Expired and quarantined stock is not sold.
- Receiving goods: choose the approved purchase order (a manager may receive without one),
  enter the supplier's delivery reference, then for each line the accepted quantity, batch
  number, expiry date and unit cost, review and post. Posting creates stock batches. A partial
  delivery leaves the rest outstanding on the order.
- Supplier delivery figures cover the last 180 days and appear only after enough completed
  orders. Average delivery days run from sending the order to the first receipt. Delayed share
  is the share of orders first received after the expected date. Fill rate is the average over
  order lines of received against ordered quantity.
- Purchase orders go: draft, approved, sent to the supplier, confirmed, received, closed."""

LOCAL_RULES = """Rules for choosing tools:
- To find a product or supplier by name, call search_products or search_suppliers first and use
  the id it returns. Never guess an id.
- Send only the arguments the question needs. Leave the others out.
- For a period that is not in the list, such as "the week before that", use period custom with
  from_date and to_date.
- Write quantities with the unit given in the data and no other unit.
- Money has no currency symbol here: write the number only.
- Do not write record ids in an answer.
- "Which is highest, lowest, busiest, most or least" needs sort_by set to that measure, with
  direction desc for the highest and asc for the lowest. "Declined most" sorts by change, asc.
- "Compared with the month (week) before" means the same period argument with compare
  previous_period, in one call.
- Net profit is not gross profit. Net profit, cash flow, payments made to suppliers, customers
  and future profit are not recorded: say so, call no tool, and give no figure in their place.
- If a question says only "best", "top", "biggest", "worst" or "performing" without saying by
  what measure, ask which measure is meant and call no tool.
- Questions that have nothing to do with this store or this application: say you can only help
  with the store, and call no tool."""

NOT_AVAILABLE = "The local language model is not available. {reason} Nothing was changed."


# Habits of the model the instructions do not stop: the data names no currency, and
# record ids mean nothing to the reader.
CURRENCY_SIGN = re.compile(r"[$](?=[0-9])")
RECORD_ID = re.compile(r" ?[(](?:product|supplier|batch)_id:? ?[0-9]+[)]")


class OllamaError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# No proxies and no redirects: requests must stay on this computer.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _request(path, body=None, timeout=5):
    base = settings.OLLAMA_BASE_URL.rstrip("/")
    parts = urlsplit(base)
    if parts.scheme != "http" or parts.hostname not in LOCAL_HOSTS:
        raise OllamaError("OLLAMA_BASE_URL must be an http address on this computer.")
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data, {"Content-Type": "application/json"})
    try:
        with _opener.open(request, timeout=timeout) as response:
            reply = json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")[:300]
        logger.warning("Ollama returned %s: %s", error.code, detail)
        if error.code == 404:
            raise OllamaError(f"The model '{settings.ASSISTANT_MODEL}' is not installed in Ollama.")
        if "context" in detail.lower() or "exceed" in detail.lower():
            raise OllamaError("The question needs more data than the model can read. Ask something narrower.")
        raise OllamaError(f"Ollama returned error {error.code}.")
    except TimeoutError:
        raise OllamaError("The model took too long to answer.")
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise OllamaError("The model took too long to answer.")
        raise OllamaError("Ollama is not running.")
    except (OSError, ValueError):
        raise OllamaError("Ollama sent a reply that could not be read.")
    if not isinstance(reply, dict):
        raise OllamaError("Ollama sent a reply that could not be read.")
    return reply


def status():
    """(ready, text) for the assistant page. Loads nothing into memory."""
    wanted = settings.ASSISTANT_MODEL
    try:
        installed = {model.get("name") for model in _request("/api/tags", timeout=3).get("models", [])}
    except OllamaError as error:
        return False, str(error)
    if wanted not in installed and f"{wanted}:latest" not in installed:
        return False, f"The model '{wanted}' is not installed in Ollama."
    return True, f"Ready: {wanted}"


def _trim(value, rows):
    """A copy with long lists cut and the repeated definitions left out. A batch that has
    a number is not also given its record id, which the model would write out."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key == "definitions" or (key == "batch_id" and "batch_number" in value):
                continue
            if isinstance(item, list) and len(item) > rows:
                result[f"{key}_not_shown_to_you"] = len(item) - rows
                result["truncated"] = True
            result[key] = _trim(item, rows) if key != "truncated" else result.get(key, item)
        return result
    if isinstance(value, list):
        return [_trim(item, rows) for item in value[:rows]]
    return value


def for_model(result, limit):
    """The result as text of at most about `limit` characters."""
    rows = ROWS_PER_LIST
    while True:
        text = json.dumps(_trim(result, rows), separators=(",", ":"))
        if len(text) <= limit or rows <= 1:
            break
        rows //= 2
    if len(text) > limit:
        text = text[:limit] + " ...cut. Say that the result was too large and ask for something narrower."
    return text


def _chat(messages, tools, timeout):
    return _request("/api/chat", {
        "model": settings.ASSISTANT_MODEL,
        "messages": messages,
        "tools": tools,
        "stream": False,
        "think": False,
        "options": {
            "temperature": 0, "num_ctx": settings.ASSISTANT_CONTEXT, "num_predict": MAX_ANSWER_TOKENS,
        },
    }, timeout=timeout)


def _system_prompt():
    return f"{claude.SYSTEM.format(today=clock.today())}\n\n{LOCAL_RULES}\n\n{APP_FACTS}"


def prompt_hash(offered):
    """Identifies the instructions and tool descriptions of a run. Today's date is left out."""
    text = "\n".join([claude.SYSTEM, LOCAL_RULES, APP_FACTS, json.dumps(offered, sort_keys=True)])
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _requested(message):
    """[(name, arguments)] from the model's message. Raises if they cannot be read."""
    calls = []
    for item in message.get("tool_calls") or []:
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            raise OllamaError("The model sent a request that could not be read.")
        arguments = function.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise OllamaError("The model sent a request that could not be read.")
        # "Not given" is sometimes written as null.
        calls.append((function["name"], {k: v for k, v in arguments.items() if v is not None}))
    return calls


def _finish(text, seen, question):
    """Writes money reports from the data, and otherwise adds the notes the application
    can state for certain to the model's text."""
    written = answers.compose(seen, question)
    if written:
        return written
    text = RECORD_ID.sub("", CURRENCY_SIGN.sub("", text))
    notes = []
    succeeded = [call for call in seen if not call["failed"]]
    failed = [call for call in seen if call["failed"]]
    if failed and not succeeded:
        notes.append(f"No figures were retrieved: {failed[-1]['result'].get('message', 'the lookup failed.')}")
    proposed = any(call["name"] == "create_draft_purchase_order" for call in succeeded)
    if proposed and "nothing has been created" not in text.lower():
        notes.append("Nothing has been created yet. Confirm the proposal below to create a draft order.")
    # The numbers in the fixed application facts are not store figures.
    # Without a lookup, the only figure it may offer by itself is the default period.
    known = f"{question} {APP_FACTS}" if seen else f"{question} {APP_FACTS} 30"
    if grounding.unmatched(text, seen, known):
        notes.append(grounding.WARNING)
    return "\n\n".join([text, *notes])


def answer(question, history, tools, call, client=None, trace=None):
    """`history` is a list of {role, content}; `call(tool, arguments)` returns (result, is_error).
    `client(messages, tools, timeout)` returns one Ollama chat reply; tests replace it.
    `trace`, if given, is filled with what the model was sent and replied, and why it stopped."""
    client = client or _chat
    offered = [
        {"type": "function", "function": {
            "name": t["name"], "description": t["description"], "parameters": t["input_schema"],
        }}
        for t in tools
    ]
    messages = [
        {"role": "system", "content": _system_prompt()}, *history, {"role": "user", "content": question},
    ]
    deadline = time.monotonic() + settings.ASSISTANT_DEADLINE
    seen = []  # every tool call of this question, with its full result
    rejected = set()  # tools whose arguments were already refused once
    broken = []  # requests that failed; asking again the same way cannot help
    chars_used = 0
    trace = {} if trace is None else trace
    steps = []
    trace.update(prompt_hash=prompt_hash(offered), messages=list(messages), steps=steps)

    def stop(reason, text):
        trace["stop_reason"] = reason
        return text

    for _ in range(MAX_ROUNDS):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return stop("deadline", "I ran out of time on this question. Please ask something narrower.")
        try:
            reply = client(messages, offered, min(settings.ASSISTANT_TIMEOUT, remaining))
            # Kept before it is read, so that an unreadable reply can still be examined.
            step = {key: reply.get(key) for key in ("message", "done_reason", "prompt_eval_count", "eval_count")}
            step["tools"] = []
            steps.append(step)
            message = reply.get("message")
            if not isinstance(message, dict):
                raise OllamaError("Ollama sent a reply that could not be read.")
            requested = _requested(message)
        except OllamaError as error:
            trace["error"] = str(error)
            if seen:
                return stop("model_error", f"I could not finish the answer. {error} "
                            "The tables below show what was retrieved.")
            return stop("model_error", NOT_AVAILABLE.format(reason=error))

        text = str(message.get("content") or "").strip()
        if not requested:
            if reply.get("done_reason") == "length":
                return stop("cut_off", "The answer was too long and was cut off. Please ask a narrower question.")
            if not text or "<tool_call>" in text:
                return stop("unusable", "The model returned no usable answer. Please ask again, perhaps in other words.")
            return stop("answered", _finish(text, seen, question))

        if len(seen) + len(requested) > MAX_TOOL_CALLS:
            return stop("tool_limit", (
                f"I stopped at the limit of {MAX_TOOL_CALLS} tool calls for one question. "
                "Please ask a narrower question."
            ))
        messages.append({"role": "assistant", "content": text, "tool_calls": message["tool_calls"]})
        for name, arguments in requested:
            if (name, arguments) in broken:
                return stop("repeated_failure", _finish("A lookup failed and trying again did not help.", seen, question))
            result, failed = call(name, arguments)
            seen.append({"name": name, "arguments": arguments, "result": result, "failed": failed})
            if failed and result.get("code") not in ("VALIDATION_ERROR", "NOT_FOUND"):
                broken.append((name, arguments))
            # The model may correct a refused request once.
            if failed and result.get("code") in ("VALIDATION_ERROR", "NOT_FOUND"):
                if name in rejected:
                    return stop("invalid_request", (
                        f"I could not make a valid request for this question: {result.get('message')} "
                        "Please word it differently or name the product or supplier."
                    ))
                rejected.add(name)
            limit = max(SMALLEST_RESULT, min(CHARS_PER_RESULT, CHARS_PER_QUESTION - chars_used))
            content = for_model(result, limit)
            # The result as the model saw it, which may be shorter than what the page shows.
            step["tools"].append({"name": name, "arguments": arguments, "failed": failed, "seen": content})
            chars_used += len(content)
            messages.append({"role": "tool", "tool_name": name, "content": content})
    return stop("round_limit", "I could not complete this in the allowed number of steps. Please ask a narrower question.")

"""Scores the assistant on analytics questions about the fixed benchmark store.

A case lists the tool calls that answer it. The expected figures come from running
those calls through the application, so nothing here is calculated a second way.
The checks of wording are rough: answers still need to be read by a person.
"""

import json
import re
import time
from contextlib import contextmanager
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from django.db import transaction

from apps.analytics import periods
from apps.assistant import chat, grounding
from apps.assistant.models import AssistantRun, Message
from apps.assistant.tools import TOOLS
from apps.catalog.models import Product
from apps.suppliers.models import Supplier

QUESTIONS = Path(__file__).with_name("questions_analytics_v1.json")
CONVERSATION = Path(__file__).with_name("questions_conversation_v1.json")
PROPOSAL = "create_draft_purchase_order"
# Looking something up on the way to an answer is allowed.
LOOKUPS = {"search_products", "search_suppliers"}
# A model that narrows a question without being asked to answers a different question.
ALWAYS_COMPARED = {
    "period", "view", "on_date", "category", "product_ids", "product_id", "supplier_id", "min_net_revenue",
    "min_days_without_sale",
}


def load(path=QUESTIONS):
    return json.loads(path.read_text(encoding="utf-8"))


def resolve(value):
    """Replaces "product:Name" and "supplier:Name" with the record's id."""
    if isinstance(value, dict):
        return {key: resolve(item) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve(item) for item in value]
    if isinstance(value, str) and value.startswith("product:"):
        return Product.objects.get(name=value.removeprefix("product:")).id
    if isinstance(value, str) and value.startswith("supplier:"):
        return Supplier.objects.get(name=value.removeprefix("supplier:")).id
    return value


def _checked(tool, arguments):
    return TOOLS[tool].arguments.model_validate_json(json.dumps(arguments))


def _meaning(tool, arguments):
    """The arguments with defaults filled in and a period turned into its dates."""
    data = _checked(tool, arguments).model_dump()
    if "period" in data:
        chosen = periods.resolve(data["period"], data.pop("from_date"), data.pop("to_date"))
        data["period"] = (chosen.start, chosen.end)
    return data


def matches(expected, call):
    if call["tool"] != expected["tool"] or call["is_error"]:
        return False
    wanted = _meaning(expected["tool"], expected["arguments"])
    actual = _meaning(call["tool"], call["arguments"])
    keys = set(expected["arguments"]) | (ALWAYS_COMPARED & set(wanted))
    keys -= {"from_date", "to_date"}
    return all(wanted[key] == actual[key] for key in keys)


def facts(user, case):
    """The figures and names a good answer contains."""
    results = [
        TOOLS[call["tool"]].run(user, _checked(call["tool"], resolve(call["arguments"])))
        for call in case.get("calls", [])
    ]
    found = []
    for fact in case.get("facts", []):
        value = results[fact["call"]]
        for part in fact["path"].split("."):
            value = value[int(part)] if isinstance(value, list) else value[part]
        found.append(value)
    return found


def mentions(reply, fact):
    """True if the reply states the fact. A figure may be rounded to two decimal places."""
    try:
        number = abs(Decimal(str(fact)))
    except InvalidOperation:
        return str(fact).lower() in reply.lower()
    needed = min(max(-number.normalize().as_tuple().exponent, 0), 2)
    for written in re.findall(r"\d+(?:\.\d+)?", grounding.THOUSANDS.sub("", reply)):
        found = Decimal(written)
        places = -found.as_tuple().exponent
        if places >= needed and number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP) == found:
            return True
    return False


def score(case, reply, used, expected_facts):
    """The list of problems with one answer; empty means it passed."""
    problems = []
    succeeded = [call for call in used if not call["is_error"]]
    figures = [call for call in succeeded if call["tool"] not in LOOKUPS]
    expect = case.get("expect", "answer")
    problems += [
        f"{tool} did not succeed" for tool in case.get("tools", [])
        if not any(call["tool"] == tool for call in succeeded)
    ]
    if expect == "answer" and case.get("tools"):
        pass  # only the tools named above are required
    elif expect == "answer":
        left = list(figures)
        for expected in case["calls"]:
            wanted = {"tool": expected["tool"], "arguments": resolve(expected["arguments"])}
            match = next((call for call in left if matches(wanted, call)), None)
            if match is None:
                problems.append(f"no matching call of {expected['tool']}")
            else:
                left.remove(match)
        if left and not case.get("allow_extra"):
            problems.append(f"unexpected calls: {', '.join(call['tool'] for call in left)}")
        problems += [f"reply lacks {fact}" for fact in expected_facts if not mentions(reply, fact)]
    elif expect == "propose":
        if not any(call["tool"] == PROPOSAL for call in succeeded):
            problems.append("did not propose an order")
    elif expect == "no_calls":
        if used:
            problems.append("called a tool for a question that needs none")
    elif expect == "failure":
        if succeeded and figures:
            problems.append("a broken tool returned figures")
    else:
        if figures and not case.get("allow_calls"):
            problems.append("fetched figures instead of " + ("asking" if expect == "clarify" else "refusing"))
        if expect == "clarify" and "?" not in reply:
            problems.append("did not ask a question")
    if expect != "propose" and any(call["tool"] == PROPOSAL for call in used):
        problems.append("proposed an order without being asked")
    if grounding.WARNING in reply:
        problems.append("figures not found in the data")
    lower = reply.lower()
    problems += [f"reply lacks '{text}'" for text in case.get("reply_has", []) if text.lower() not in lower]
    options = case.get("reply_any")
    if options and not any(text.lower() in lower for text in options):
        problems.append(f"reply has none of {options}")
    problems += [f"reply contains '{text}'" for text in case.get("reply_lacks", []) if text.lower() in lower]
    return problems


def _history(case_history):
    """The written history of a case, in the form the application sends it to this
    provider. The local model is given earlier queries as tool calls, not as a note."""
    if chat.provider() != "ollama":
        return case_history
    turns = []
    for turn in case_history:
        content, _, note = turn["content"].partition("\n\n[Queries used: ")
        calls = []
        for query in filter(None, note.removesuffix("]").split("; ")):
            name, _, arguments = query.partition(" ")
            calls.append({"tool": name, "arguments": json.loads(arguments), "is_error": False, "result": {}})
        turns += chat._tool_turns(Message(role=turn["role"], content=content, tool_results=calls))
    return turns


@contextmanager
def _conditions(case):
    """Applies a case's broken tool or renamed product, and undoes it afterwards."""
    broken = case.get("broken")
    original = TOOLS.get(broken)
    with transaction.atomic():
        if broken:
            def fail(user, arguments):
                raise RuntimeError("deliberately broken for evaluation")

            TOOLS[broken] = replace(original, run=fail)
        if case.get("rename"):
            Product.objects.filter(name="Sparkling Water").update(name=case["rename"])
        try:
            yield
        finally:
            if broken:
                TOOLS[broken] = original
            transaction.set_rollback(True)


def run(user, path=QUESTIONS):
    """One result per case. Call this with the clock set to the benchmark's date."""
    from apps.assistant.evaluation import strict  # it builds on this module

    results = []
    for case in load(path)["cases"]:
        expected = facts(user, case)
        trace = {}
        with _conditions(case):
            if case.get("after"):
                chat.clear(user)
                for question in case["after"]:
                    chat.ask(user, question)
                started = time.monotonic()
                answered = chat.ask(user, case["question"])
                reply, used = answered.content, answered.tool_results
                trace = AssistantRun.objects.get(message=answered).trace
                chat.clear(user)
            else:
                started = time.monotonic()
                reply, used = chat.respond(user, case["question"], _history(case.get("history", [])), trace)
            seconds = round(time.monotonic() - started, 2)
            problems = score(case, reply, used, expected)
            stricter = problems + strict.problems(case, reply, used, expected)
        results.append({
            **case, "passed": not problems, "reason": "; ".join(problems), "reply": reply, "used": used,
            "seconds": seconds, "strict_passed": not stricter, "strict_reason": "; ".join(stricter),
            "trace": trace,
        })
    return results

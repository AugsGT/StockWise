"""The assistant page."""

from django.shortcuts import redirect, render

from apps.analytics import periods
from apps.assistant import chat, investigate, ollama, proposals
from apps.core.errors import ServiceError
from apps.core.values import parse_date
from apps.web import analytics_display
from apps.web.helpers import act, attempt, page

EXAMPLES = [
    "What should I reorder?",
    "What expires in the next 7 days?",
    "Which batches are at risk of expiring?",
    "Which products are selling faster?",
    "Which suppliers are late?",
    "Draft purchase orders",
]


def _cell(value):
    if value is None:
        return "-"
    if value is True or value is False:
        return "Yes" if value else "No"
    if isinstance(value, dict):
        return ", ".join(f"{key}: {_cell(item)}" for key, item in value.items())
    if isinstance(value, list):
        return "; ".join(str(_cell(item)) for item in value) or "-"
    return value


# A record number is left out of a table that already names the record.
NAMED_BY = {
    "product_id": {"name", "product"},
    "supplier_id": {"supplier_name", "name"},
    "batch_id": {"batch_number"},
}


def _table(title, items):
    columns = [name for name in items[0] if not NAMED_BY.get(name, set()) & set(items[0])]
    return {
        "title": title, "columns": [name.replace("_", " ") for name in columns],
        "rows": [[_cell(item.get(name)) for name in columns] for item in items],
    }


def _tables(used):
    """The data behind an answer, one table per tool result."""
    tables = []
    for call in used:
        result, title = call["result"], call["tool"].replace("_", " ")
        if call["is_error"]:
            tables.append({"title": title, "error": result["message"]})
            continue
        if "report" in result:
            tables.append({"analytics": analytics_display.present(result, title.capitalize())})
            continue
        for key, label in [("items", title), ("daily", title), ("expired_items", "already expired"),
                           ("metrics", "supplier figures"), ("batches", "batches"),
                           ("findings", "findings"), ("evidence", "evidence")]:
            if result.get(key):
                tables.append(_table(label, result[key]))
        if result.get("truncated"):
            tables.append({"title": title, "note": f"Showing part of {result['total_count']} records."})
    return tables


REPORT_STATUS = {
    "COMPLETE": "Investigation complete", "INCOMPLETE": "Investigation incomplete",
}


def _report(message):
    """The investigation behind an answer, ready for the template, or None."""
    run = getattr(message, "run", None)
    report = run.trace.get("investigation") if run else None
    if not report or "premise" not in report:
        return None
    findings = {
        verdict: [f for f in report["findings"] if f["verdict"] == verdict]
        for verdict in ("SUPPORTED", "CONTRADICTED")
    }
    return {
        **report, "supported": findings["SUPPORTED"], "contradicted": findings["CONTRADICTED"],
        "status_text": REPORT_STATUS[report["status"]],
        "advice_text": investigate.STATUS[report["recommendation"]["status"]],
    }


def _looking_at(data):
    """The period chosen on the analytics page, as a note for the language model."""
    name = data.get("period", "")
    if name not in periods.NAMES:
        return ""
    try:
        period = periods.resolve(
            name, parse_date(data.get("from") if name == "custom" else None, "from date"),
            parse_date(data.get("to") if name == "custom" else None, "to date"),
        )
    except ServiceError:
        return ""
    return (
        f"[The user is looking at {period.start} to {period.end} ({name}) on the Business analytics page. "
        "Use that period unless the question names another.]"
    )


@page("assistant.use")
def assistant(request):
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "ask":
            attempt(request, lambda: chat.ask(
                request.user, request.POST.get("question", ""), _looking_at(request.POST)
            ))
        elif action == "clear":
            return act(request, lambda: chat.clear(request.user), "Conversation cleared.", "assistant")
        elif action in ("confirm", "reject"):
            action_id = request.POST.get("action_id", "")
            action_id = int(action_id) if action_id.isdecimal() and len(action_id) < 18 else 0
            if action == "reject":
                return act(request, lambda: proposals.reject(request.user, action_id),
                           "Proposal rejected. Nothing was created.", "assistant")
            ok, order = attempt(request, lambda: proposals.confirm(request.user, action_id),
                                "Draft purchase order created. It still needs approval.")
            if ok:
                return redirect("order-detail", order.id)
        return redirect("assistant")
    mode = chat.provider()
    conversation = []
    for m in chat.messages(request.user).select_related("run"):
        report = _report(m)
        conversation.append({
            "role": m.role, "content": m.content, "at": m.created_at, "report": report,
            # A report shows its own evidence.
            "tables": [] if report else _tables(m.tool_results),
        })
    model_ready, model_state = ollama.status() if mode == "ollama" else (None, "")
    return render(request, "assistant.html", {
        "model_ready": model_ready, "model_state": model_state,
        "mode": mode, "mode_label": chat.PROVIDERS[mode], "conversation": conversation,
        "proposals": proposals.pending(request.user), "examples": EXAMPLES,
    })

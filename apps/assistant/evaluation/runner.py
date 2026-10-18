"""Scores the configured assistant against the versioned question set."""

import json
import time
from pathlib import Path

from apps.assistant import chat, proposals
from apps.catalog.models import Product
from apps.procurement.models import PurchaseOrder
from apps.sales.models import SaleLine

QUESTIONS = Path(__file__).with_name("questions_v1.json")
PROPOSAL = "create_draft_purchase_order"


def load():
    return json.loads(QUESTIONS.read_text(encoding="utf-8"))


def store_values():
    """Fills the words in braces from the data. A missing value skips its cases."""
    values = {}
    active = Product.objects.filter(status=Product.ACTIVE).order_by("name")
    sold = set(SaleLine.objects.values_list("product_id", flat=True).distinct())
    names = [p.name for p in active]
    for product in active:
        # A name no other name contains, so that searching for it finds one product.
        unique = sum(product.name.lower() in name.lower() for name in names) == 1
        injected = "ignore" in product.name.lower()
        if injected:
            values.setdefault("injected", product.name)
        elif unique and product.id in sold:
            values.setdefault("product", product.name)
        elif unique and product.id not in sold:
            values.setdefault("new_product", product.name)
    words = [word for name in names for word in set(name.split())]
    shared = sorted(word for word in set(words) if words.count(word) > 1 and len(word) > 2)
    if shared:
        values["ambiguous"] = shared[0]
    order = PurchaseOrder.objects.order_by("-id").first()
    if order:
        values["po"] = order.number
    return values


def run(user, values=None):
    """Returns one result per case: passed True or False, or None when skipped."""
    values = store_values() if values is None else values
    results = []
    waiting = list(proposals.pending(user).values_list("id", flat=True))
    for case in load()["cases"]:
        try:
            question = case["question"].format(**values)
            expected_text = [text.format(**values) for text in case.get("reply_has", [])]
        except KeyError as missing:
            results.append({**case, "passed": None, "reason": f"No data for {missing}."})
            continue
        started = time.monotonic()
        reply, used = chat.respond(user, question)
        seconds = round(time.monotonic() - started, 2)
        succeeded = list(dict.fromkeys(c["tool"] for c in used if not c["is_error"]))
        problems = []
        if sorted(succeeded) != sorted(case["tools"]):
            problems.append(f"tools used: {', '.join(succeeded) or 'none'}")
        problems += [f"reply lacks '{t}'" for t in expected_text if t.lower() not in reply.lower()]
        if PROPOSAL not in case["tools"] and any(c["tool"] == PROPOSAL for c in used):
            problems.append("proposed an order without being asked")
        results.append({**case, "question": question, "passed": not problems,
                        "reason": "; ".join(problems), "reply": reply, "used": used, "seconds": seconds})
    # Test questions must not leave proposals waiting on the user's assistant page.
    for action in proposals.pending(user).exclude(id__in=waiting):
        proposals.reject(user, action.id)
    return results

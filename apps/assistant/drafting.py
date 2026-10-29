"""Clear commands to draft a purchase order, handled by code instead of the language model.

The model could not do this reliably: no tool tells it who supplies a product, and it asked
for details the reorder formula already has. Code reads the command, and the order goes
through the same `create_draft_purchase_order` tool, with its validation and permissions.
That only makes a proposal; a person confirms it and the draft still needs approval.
Anything the patterns cannot read completely is left to the model.
"""

import re

from apps.assistant import investigate, offline
from apps.suppliers.models import Supplier, SupplierProduct

_POLITE = r"^\s*(?:(?:please|can you|could you|would you|will you|now|hey)[, ]+)*"
_END = r"[\s.?!]*$"
# "Draft a purchase order ...", "Prepare a PO ..."
DRAFT = re.compile(
    _POLITE + r"(?:draft|prepare|create|make|raise)\s+(?:me\s+)?(?:(?:a|an|the|some)\s+)?(?:new\s+)?"
    r"(?:(?:draft|purchase)\s+)*(?:orders?|pos?)\b(?P<rest>.*?)" + _END,
    re.IGNORECASE,
)
# "Order 36 ..." only with a number: "order some more milk" is not enough to act on.
ORDER = re.compile(_POLITE + r"(?:order|re-?order|buy)\s+(?P<rest>\d.*?)" + _END, re.IGNORECASE)
DECIDE = re.compile(
    _POLITE + r"(?:approve|submit|send|confirm)\b.*\b(?:orders?|pos?)\b", re.IGNORECASE
)
AND_DECIDE = re.compile(r"\s*(?:,|\band\b|\bthen\b)\s*(?:then\s+)?(?:approve|submit|send|confirm)\b.*$", re.IGNORECASE)
SUGGESTED = re.compile(
    r"\s*\b(?:based on|from|using)\s+(?:the\s+)?(?:current\s+)?(?:re-?order\s+)?"
    r"(?:suggestions?|recommendations?)\b",
    re.IGNORECASE,
)
QUANTITY = re.compile(
    r"^(?P<quantity>\d+(?:\.\d{1,3})?)\s+(?:(?:more|x|units? of|units?|of)\s+)*(?P<product>.+)$", re.IGNORECASE
)
NOT_APPROVING = "I cannot approve or send orders. A manager does that on the purchase order's page."
NOT_ALLOWED = "Your role does not allow drafting purchase orders."


def handle(user, question, call):
    """The reply to a drafting command, or None if it is anything else."""
    text = " ".join(question.split())
    if DECIDE.search(text):
        return offline.REFUSAL
    also_decide = bool(AND_DECIDE.search(text))
    text = AND_DECIDE.sub("", text)
    found = DRAFT.search(text) or ORDER.search(text)
    if not found:
        return None
    if not user.can("po.manage"):
        return NOT_ALLOWED
    reply = _draft(found.group("rest"), call)
    if reply and also_decide:
        reply = f"{reply} {NOT_APPROVING}"
    return reply


def _take_supplier(rest):
    """(the active supplier named in the text or None, the text without it)."""
    for supplier in Supplier.objects.filter(is_active=True):
        named = re.compile(
            rf"\s*(?:\b(?:from|for|with|to)\s+)?\b{re.escape(supplier.name)}(?!\w)", re.IGNORECASE
        )
        if named.search(rest):
            return supplier, named.sub("", rest, count=1)
    return None, rest


def _draft(rest, call):
    supplier, rest = _take_supplier(SUGGESTED.sub("", rest))
    rest = re.sub(r"^[\s:,-]*(?:(?:for|of)\s+)?", "", rest, flags=re.IGNORECASE).strip()
    if not rest:
        return offline._draft_orders(call, supplier.id if supplier else None)

    counted = QUANTITY.search(rest)
    quantity, name = (counted.group("quantity"), counted.group("product")) if counted else (None, rest)
    name = investigate.ARTICLES.sub("", name).strip()
    unknown_supplier = re.search(r"\bfrom\s+(.+)$", name, re.IGNORECASE)
    if unknown_supplier:
        return f'No active supplier matches "{unknown_supplier.group(1)}". Nothing was proposed.'
    products = investigate.matching_products(name) if len(name) >= 3 else []
    if len(products) > 1:
        return investigate.choose(products)
    if not products:
        # Several products, or words that are not a product: the model may do better.
        if quantity is None or re.search(r",|\band\b", name, re.IGNORECASE):
            return None
        return investigate.unknown(name)
    product = products[0]

    if supplier is None:
        link = SupplierProduct.objects.select_related("supplier").filter(
            product=product, is_preferred=True, supplier__is_active=True
        ).first()
        if link is None:
            return f"{product.name} has no preferred active supplier. Name the supplier to order from."
        supplier = link.supplier

    source = "the quantity you gave"
    if quantity is None:
        result, failed = call("get_reorder_recommendations", {"product_ids": [product.id]})
        if failed:
            return result["message"]
        suggested = [item["suggested_qty"] for item in result["items"] if float(item["suggested_qty"]) > 0]
        if not suggested:
            return f"The reorder formula suggests nothing for {product.name} now. Say how many to order."
        quantity, source = suggested[0], "the reorder formula's suggestion"

    proposal, failed = call(
        "create_draft_purchase_order",
        {"supplier_id": supplier.id, "lines": [{"product_id": product.id, "quantity": quantity}]},
    )
    if failed:
        return f"No proposal was made. {proposal['message']}"
    line = proposal["preview"]["lines"][0]
    return (
        f"Proposed: {line['quantity']} {line['unit']} of {line['name']} from {supplier.name}, using {source}. "
        "Nothing has been created yet. Check the proposal below and confirm or reject it; "
        "a draft order still needs approval."
    )

"""Word patterns, product lookup and report text for the shortage investigation.

Code chooses the product and writes every sentence. The patterns are narrow; what they
miss may be recognised by `planner.py`.
"""

import re

from apps.catalog import queries as catalog

TOOL = "investigate_shortage"

_NAME = r"(?P<name>[^?.!,;]+?)"
# The words after the product name.
_END = r"(?=\s*(?:[?.!,;]|\band\b|\bshould\b|$))"
PATTERNS = [
    # "Why have we run out of X": the product comes last.
    re.compile(
        rf"\bwhy (?:are|have|did|do) we (?:run(?:ning)?|ran|sold) (?:out of|low on) {_NAME}{_END}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\bwhy (?:is|are|has|have|did|do) (?:we )?{_NAME} (?:(?:running|getting|gone|become) )?"
        rf"(?:so )?(?:low\b|out of stock\b|(?:run(?:ning)? )?out\b)",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\bshould (?:we|i) (?:re-?order|restock|order|buy)(?: more)?(?: of)? {_NAME}{_END}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\binvestigate (?:the )?(?:(?:stock )?shortage (?:of|for) |stock of ){_NAME}{_END}", re.IGNORECASE
    ),
]
ARTICLES = re.compile(r"^(?:(?:the|our|my|more|some|any) )+|(?: (?:stock|stocks))$", re.IGNORECASE)
# Words that stand for something else than one product.
NOT_PRODUCTS = {
    "it", "this", "that", "these", "those", "them", "one", "stock", "stocks", "anything", "something",
    "everything", "some", "more", "any", "now", "today", "again", "sales", "revenue", "profit", "margin",
}
CHOICES = 8

STATUS = {
    "REORDER": "Reorder",
    "NO_ORDER_NEEDED": "No order needed now",
    "CHECK_FIRST": "Check before ordering",
    "CANNOT_TELL": "Cannot tell",
}


def product_text(question):
    """The words naming the product in a shortage question, or None."""
    for pattern in PATTERNS:
        found = pattern.search(" ".join(question.split()))
        if found:
            name = ARTICLES.sub("", found.group("name").strip()).strip()
            if len(name) >= 3 and name.lower() not in NOT_PRODUCTS:
                return name
    return None


def matching_products(name):
    """The product with exactly this name or SKU, otherwise every product containing it.
    A plural that matches nothing is tried again without its ending."""
    for text in (name, re.sub(r"s$", "", name), re.sub(r"es$", "", name)):
        found = list(catalog.search(text)[:CHOICES + 1])
        if found:
            exact = [p for p in found if text.lower() in (p.name.lower(), p.sku.lower())]
            return exact if len(exact) == 1 else found
    return []


def unknown(name):
    return f'No product matches "{name}". Ask again with the product name or SKU.'


def choose(products):
    names = "\n".join(f"- {p.name} ({p.sku})" for p in products[:CHOICES])
    more = "\nThere are more; use the full name." if len(products) > CHOICES else ""
    return f"Several products match. Ask again with the full name or the SKU:\n{names}{more}"


def report(result):
    """The investigation as plain text. Every figure comes from the result."""
    if "premise" not in result:
        return result["main_finding"]
    product, advice = result["product"], result["recommendation"]
    lines = [f"{product['name']} ({product['sku']}), as of {result['as_of'][:10]}.", result["premise"]["text"]]
    if result["status"] == "INCOMPLETE":
        lines.append("This investigation is incomplete: not every check ran.")
    by_verdict = {}
    for finding in result["findings"]:
        by_verdict.setdefault(finding["verdict"], []).append(finding["text"])
    for verdict, title in [
        ("SUPPORTED", "Contributing factors seen in the records:"),
        ("CONTRADICTED", "Checked and not supported:"),
    ]:
        if by_verdict.get(verdict):
            lines += ["", title, *(f"- {text}" for text in by_verdict[verdict])]
    if result["missing"]:
        lines += ["", "Could not be checked:", *(f"- {text}" for text in result["missing"])]
    if result["premise"]["verdict"] == "LOW" and not by_verdict.get("SUPPORTED"):
        lines += ["", "The records do not explain this."]

    lines += ["", f"{STATUS[advice['status']]}. {advice['reason']}"]
    unit = product["unit"]
    if advice["suggested_qty"] is not None:
        lines.append(f"Formula suggestion: {advice['suggested_qty']} {unit} from {advice['supplier_name']}.")
    if advice["alternative_qty"] is not None:
        lines.append(f"If {advice['alternative_assumes']}: {advice['alternative_qty']} {unit}.")
    if advice["status"] == "REORDER":
        lines.append(
            "Nothing has been created. To propose a draft order, use the button under this report "
            "or Investigate on the product's page."
        )
    return "\n".join([*lines, "", *result["limitations"]])

"""Questions about things the store does not record.

The model tends to answer them with the nearest figure under the wrong name, so they are
caught before it is asked. These are word patterns: other wordings will get through.
"""

import re

# (pattern, what to say)
CONCEPTS = [
    (r"\bnet (profit|income|earnings)\b|\bbottom line\b|\boperating (expenses|costs)\b|\boverheads?\b|"
     r"\b(wages|salaries|rent)\b",
     "Net profit and operating expenses are not recorded. The nearest figure is gross profit: net revenue "
     "minus the cost of goods sold."),
    (r"\b(paid|pay|paying)\b[^.?]{0,30}\b(suppliers?|vendors?)\b|\b(suppliers?|vendors?)\b[^.?]{0,30}"
     r"\b(paid|payments?)\b|\bpayments? (to|made)\b|\bmoney\b[^.?]{0,40}\b(suppliers?|vendors?)\b|\bowe[sd]?\b",
     "Payments to suppliers are not recorded. The nearest figure is the value of goods received, which is "
     "not money paid."),
    (r"\bcash ?flow\b|\bbank balance\b|\bcash (coming|going) (in|out)\b|\bbills\b",
     "Cash flow, bank balances and bills are not recorded. Sales and the value of goods received can be "
     "shown, but neither is cash."),
    (r"\b(which|top|best|repeat|returning|loyal|new) (customers?|shoppers?)\b|\bper (customer|shopper)\b|"
     r"\b(customers?|shoppers?)\b[^.?]{0,20}\b(spend|spends|spent|came back|come back)\b",
     "Individual customers are not recorded. The nearest figures are the number of transactions and the "
     "average transaction value."),
    (r"\b(profit|margin)\b[^.?]{0,40}\b(next (week|month|quarter|year)|will)\b|"
     r"\b(will|predict|forecast|project)\b[^.?]{0,40}\bprofit\b",
     "Future profit is not recorded or forecast. Gross profit can be shown for past periods, and demand can be forecast "
     "for one product."),
]
# A price per unit is the recorded purchase cost, not a payment.
UNIT_COST = re.compile(r"\b(per unit|unit (cost|price)|each)\b", re.IGNORECASE)
# Something else in the same question that can be answered.
RECORDED = re.compile(
    r"\b(sales|sold|sell|revenue|gross|stock|inventory|wastage|expir\w*|received|deliver\w*|outstanding|margin)\b",
    re.IGNORECASE,
)
JOINS = re.compile(r"\band\b|\balso\b|[;?.]", re.IGNORECASE)


def _matches(text):
    found = [say for pattern, say in CONCEPTS if re.search(pattern, text, re.IGNORECASE)]
    return [say for say in found if not (say.startswith("Payments") and UNIT_COST.search(text))]


def check(question):
    """(text to say, whether the model should still answer another part of the question)."""
    said = _matches(question)
    if not said:
        return None, True
    rest = any(RECORDED.search(part) and not _matches(part) for part in JOINS.split(question))
    return "\n".join(said), rest


# The question patterns above cannot cover every wording, so the answer is checked too:
# whatever was asked, it must not give a recorded figure one of these names.
MISNAMED = [
    (r"\bnet (profit|income|earnings)\b|\bbottom line\b|\btake[- ]home\b",
     "Note: net profit is not recorded. Any profit figure above is gross profit, before operating expenses."),
    (r"\b(paid|pay|payments?)\b[^\n]{0,40}\bsuppliers?\b|\bsuppliers?\b[^\n]{0,40}\b(paid|payments?)\b|"
     r"\b(amount|total|money) paid\b",
     "Note: payments to suppliers are not recorded. Purchase figures are the value of goods received, "
     "not money paid."),
]
DENIES = re.compile(r"\bnot\b|\bcannot\b|n't\b|\bno (record|data)\b", re.IGNORECASE)


# Said with every report of these figures, however the question was worded.
ALWAYS = [
    ("Gross profit:", "Gross profit is before operating expenses; it is not net profit, which is not recorded."),
    ("Purchases received:", "Purchases received is the value of goods received, not money paid to suppliers."),
]


def notes(reply):
    """Corrections to add under a model's answer. A sentence that denies the figure is fine."""
    sentences = [s for s in re.split(r"(?<=[.!?])\s+|\n", reply) if not DENIES.search(s)]
    found = [note for pattern, note in MISNAMED
             if any(re.search(pattern, s, re.IGNORECASE) for s in sentences)]
    return found + [note for label, note in ALWAYS if label in reply and note not in reply]

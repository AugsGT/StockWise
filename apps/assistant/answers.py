"""The text of an answer about money reports, written from the tool results.

The model chooses the report. The figures, their names, the period and the filters are
written here, so a figure cannot be given the wrong label. Only the figures the question
or the sorting asks about are written; the table under the answer has the rest.
"""

import re

from apps.analytics.service import FIELDS

REPORTS = {"analyse_sales", "get_inventory_value", "analyse_procurement", "analyse_inventory_performance"}
# These only find ids for another call.
LOOKUPS = {"search_products", "search_suppliers"}
TITLES = {
    "sales": "Sales", "inventory_value": "Stock value", "inventory_performance": "Stock performance",
    "procurement": "Purchasing",
}
# (words in the question, the figures they ask for)
ASKED = {
    "sales": [
        (r"\bprofit|\bclear(ed)? on\b", ["gross_profit"]),
        (r"\bmargin", ["margin_pct", "gross_profit"]),
        (r"\bcost", ["cogs"]),
        (r"\brevenue|\bbrought in\b|\bafter tax\b", ["net_revenue"]),
        (r"(?<!how many )\bsales\b|\btakings\b|\bturnover\b", ["sales_value"]),
        (r"\bunits?\b|\bhow many\b(?!.*\b(sales|transactions)\b)", ["units"]),
        (r"\btransactions?\b|\bhow many sales\b", ["transactions"]),
        (r"\baverage (basket|transaction|sale)\b", ["avg_transaction_value"]),
        (r"\brefund", ["refunds"]),
        (r"\bdiscount", ["discounts"]),
        (r"\breturn", ["returned_units"]),
    ],
    "inventory_value": [
        (r"\bexpired\b", ["expired_value"]),
        (r"\bquarantin", ["held_value"]),
        (r"\bsellable\b", ["sellable_value"]),
    ],
    "inventory_performance": [
        (r"\bwast|\bexpir|\blost\b|\bloss", ["loss_value"]),
        (r"\bturn(s|over)\b", ["turns"]),
        (r"\badjust", ["adjustment_value"]),
        (r"\bwithout\b|\bdust\b|\bnot s(old|elling)\b|\bunsold\b|n't sold\b", ["days_since_sale", "stock_value"]),
        (r"\bstockouts?\b|\bout of stock\b|\bran out\b", ["stockout_days"]),
        (r"\bcover\b", ["days_of_cover"]),
    ],
    "procurement": [
        (r"\bdeliver(y|ies)\b", ["receipts"]),
        (r"\bunit (cost|price)|\bper unit\b|\bprice", ["avg_unit_cost"]),
        (r"\bquantity\b|\bunits\b", ["quantity"]),
    ],
}
# Written when the question names no figure of the report.
USUAL = {
    "sales": ["sales_value", "net_revenue", "gross_profit"],
    "inventory_value": ["stock_value"],
    "inventory_performance": ["stock_value"],
    "procurement": ["purchase_value", "outstanding_value"],
}
# The figure a report is about, written whatever else is asked.
ALWAYS = {"inventory_value": ["stock_value"], "procurement": ["purchase_value", "outstanding_value"]}
ROW_NAMES = ["name", "supplier_name", "weekday", "date", "week_start", "month_start", "hour", "status"]
ROWS = 10
ASKS_WHY = re.compile(r"\bwhy\b|\bwhat (made|caused)\b", re.IGNORECASE)


def _label(key):
    return FIELDS.get(key, (key.replace("_", " ").capitalize(),))[0]


def _heading(call):
    result = call["result"]
    title = TITLES[result["report"]]
    period, filters = result.get("period"), result.get("filters") or {}
    if period:
        title += f", {period['from']} to {period['to']}"
        if not period["finished"]:
            title += " (includes today, not finished)"
    elif filters.get("on_date"):
        title += f" on {filters['on_date']}"
    else:
        title += ", as of now"
    if filters.get("category"):
        title += f", category {filters['category']}"
    if filters.get("product_ids") or filters.get("supplier_id"):
        title += ", selected products or supplier only"
    if result.get("comparison"):
        earlier = result["comparison"]
        title += f", compared with {earlier['from']} to {earlier['to']}"
    return f"{title}:"


def _total(key, entry):
    if entry.get("value") is None:
        return f"{_label(key)}: not recorded"
    text = f"{_label(key)}: {entry['value']}"
    if entry.get("previous") is not None:
        text += f" (earlier {entry['previous']}, change {entry.get('change')}"
        text += f", {entry['change_pct']}%)" if entry.get("change_pct") else ")"
    return text


def _wanted(result, question):
    """The keys of the figures to write, the one the rows are sorted by first."""
    report = result["report"]
    asked = [
        key for pattern, keys in ASKED[report] if re.search(pattern, question, re.IGNORECASE) for key in keys
    ]
    sort_by = [result["sort_by"]] if result.get("sort_by") else []
    return list(dict.fromkeys([*sort_by, *ALWAYS.get(report, []), *(asked or USUAL[report])]))


def _row(result, row, wanted):
    name = next((str(row[key]) for key in ROW_NAMES if row.get(key)), "Row")
    keys = [key for key in wanted if row.get(key) is not None]
    # A row may not have what was asked for, only what the report is usually about.
    keys = keys or [key for key in USUAL[result["report"]] if row.get(key) is not None]
    if row.get("change") is not None:
        keys = list(dict.fromkeys([*keys, "previous_net_revenue", "change"]))
    figures = [f"{_label(key).lower()} {row[key]}" for key in keys if row.get(key) is not None]
    return f"- {name}: {', '.join(figures)}"


def _report(call, question):
    result = call["result"]
    wanted = _wanted(result, question)
    totals = result["totals"]
    shown = [key for key in wanted if key in totals] or [key for key in USUAL[result["report"]] if key in totals]
    lines = [_heading(call)]
    lines += [_total(key, totals[key]) for key in shown]
    rows = result.get("items") or []
    lines += [_row(result, row, wanted) for row in rows[:ROWS]]
    count = max(result.get("total_count") or 0, len(rows))
    if rows and count > ROWS:
        lines.append(f"{count - min(len(rows), ROWS)} more rows are not written here.")
    lines += result.get("observations") or []
    quality = result.get("quality") or {}
    lines += [
        f"Note: {note}" for note in quality.get("notes", [])
        if quality.get("status") == "not_recorded" or "synthetic" in note or "Records start" in note
    ]
    return "\n".join(lines)


def compose(seen, question=""):
    """The answer text, or None where the model's own words are used: another kind of tool
    was called, a call failed, or no report was retrieved."""
    if any(call["failed"] for call in seen):
        return None
    reports = [call for call in seen if call["name"] not in LOOKUPS]
    if not reports or any(call["name"] not in REPORTS for call in reports):
        return None
    text = "\n\n".join(_report(call, question) for call in reports)
    if ASKS_WHY.search(question) and "do not show why" not in text:
        text += "\n\nThe records show what happened, not why."
    return text

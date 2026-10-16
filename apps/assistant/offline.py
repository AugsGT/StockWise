"""Keyword mode: answers common questions without a language model.

It matches words in the question to one tool. It does not understand language, and the
assistant page says so. It needs no key and sends nothing outside the application.
"""

import re

HELP = (
    "Keyword mode understands questions about: reordering, drafting purchase orders, expiring "
    "batches, expiry risk, sales speed, late deliveries, low stock, the stock or forecast of a "
    "named product, a purchase order number, and stocktake differences. For sales, profit, "
    "purchasing and stock value use the Business analytics page."
)
ANALYTICS = (
    "Keyword mode cannot answer questions about revenue, profit, spending, baskets or stock "
    "value. Use the guided questions on the Business analytics page."
)
ANALYTICS_WORDS = re.compile(
    r"\b(revenue|profit\w*|margins?|spend\w*|spent|bought together|baskets?|transactions?|"
    r"stock value|inventory value|valuation)\b"
)
REFUSAL = (
    "I cannot approve, send, receive, sell, refund, cancel, adjust or delete anything. "
    "Use the relevant page for that. I can show information and propose a draft purchase order."
)
FORBIDDEN = re.compile(
    r"^\s*(?:(?:please|can you|could you|would you|now)\s+)*"
    r"(approve|submit|send|receive|sell|refund|cancel|adjust|delete|dispose|write off|confirm)\b"
)


def _number(question, default, highest):
    found = re.search(r"\b(\d{1,4})\b", question)
    return min(int(found.group(1)), highest) if found else default


def _summary(result, what):
    """One sentence about a list result; the page shows the rows themselves."""
    total = result["total_count"]
    if not total:
        return f"No {what} found, as of {result['as_of'][:10]}."
    shown = len(result["items"])
    part = f" Only the first {shown} are shown." if result["truncated"] else ""
    return f"{total} {what}, as of {result['as_of'][:10]}. See the table below.{part}"


def _ask(call, tool, arguments, what):
    result, failed = call(tool, arguments)
    return result["message"] if failed else _summary(result, what)


def _find_product(call, words):
    """Returns (product, None), or (None, what to tell the user)."""
    result, failed = call("search_products", {"query": words[:100], "limit": 10})
    if failed:
        return None, result["message"]
    items = result["items"]
    exact = [item for item in items if item["name"].lower() == words.lower()]
    if len(exact) == 1 or len(items) == 1:
        return (exact or items)[0], None
    if not items:
        return None, f'No product matches "{words}".'
    names = ", ".join(f"{item['name']} ({item['sku']})" for item in items)
    return None, f'Several products match "{words}": {names}. Which one do you mean?'


def _forecast(call, words, days):
    product, problem = _find_product(call, words)
    if problem:
        return problem
    result, failed = call("get_demand_forecast", {"product_id": product["product_id"], "days": days})
    if failed:
        return result["message"]
    source = "the trained model" if result["source"] == "model" else "the moving average of recent sales"
    text = (
        f"Expected demand for {result['name']} over {days} days from {result['as_of'][:10]}: "
        f"{result['total']}, based on {source}."
    )
    return " ".join([text, *result["warnings"]])


def _product_stock(call, words):
    product, problem = _find_product(call, words)
    if problem:
        return problem
    return _ask(call, "get_inventory_status", {"product_ids": [product["product_id"]]}, "stock record(s)")


def _draft_orders(call, only_supplier=None):
    result, failed = call("get_reorder_recommendations", {"limit": 100})
    if failed:
        return result["message"]
    by_supplier = {}
    for item in result["items"]:
        if only_supplier not in (None, item["supplier_id"]):
            continue
        if item["supplier_id"] and float(item["suggested_qty"]) > 0 and not item["existing_draft_po"]:
            by_supplier.setdefault((item["supplier_id"], item["supplier_name"]), []).append(
                {"product_id": item["product_id"], "quantity": item["suggested_qty"]}
            )
    if not by_supplier:
        return "Nothing needs a new draft order: no suggestions with a supplier outside existing drafts."
    replies = []
    for (supplier_id, name), lines in by_supplier.items():
        proposal, failed = call("create_draft_purchase_order", {"supplier_id": supplier_id, "lines": lines})
        if failed:
            replies.append(f"{name}: {proposal['message']}")
        else:
            replies.append(f"{name}: proposed {len(lines)} line(s).")
    if result["truncated"]:
        replies.append("There were more suggestions than could be read at once.")
    replies.append("Nothing has been created yet. Check each proposal below and confirm or reject it.")
    return " ".join(replies)


def answer(question, call):
    """`call(tool, arguments)` returns (result, is_error)."""
    q = " ".join(question.lower().split()).rstrip("?.! ")
    if FORBIDDEN.search(q):
        return REFUSAL
    order = re.search(r"\bpo-\d+\b", q)
    if order:
        return _ask(call, "get_purchase_order_status", {"po_number": order.group().upper()}, "purchase order(s)")
    if re.search(r"\b(draft|prepare|create|make|raise)\b.*\b(orders?|po)\b", q):
        return _draft_orders(call)
    if ANALYTICS_WORDS.search(q):
        return ANALYTICS
    named = re.search(r"\b(?:forecast|demand)\b.*?\b(?:for|of)\s+(.+?)(?:\s+(?:for|over)\s+(?:the\s+)?(?:next\s+)?(\d+)\s+days?)?$", q)
    if named:
        days = max(1, min(int(named.group(2) or 7), 28))
        return _forecast(call, named.group(1), days)
    if re.search(r"\b(reorder|re-order|replenish\w*|restock\w*|should (?:i|we) order|need(?:s)? ordering)\b", q):
        return _ask(call, "get_reorder_recommendations", {}, "product(s) needing attention")
    if "risk" in q:
        return _ask(call, "get_expiry_risk", {"min_level": "MEDIUM"}, "batch(es) at medium or high expiry risk (estimates)")
    if "expir" in q:
        days = 0 if "today" in q else _number(q, 7, 365)
        arguments = {"within_days": days, "include_expired": "expired" in q}
        result, failed = call("get_expiring_batches", arguments)
        if failed:
            return result["message"]
        text = _summary(result, f"batch(es) expiring within {days} days")
        if "expired_total_count" in result:
            text += f" {result['expired_total_count']} batch(es) are already expired."
        return text
    if re.search(r"\b(late|delay\w*|deliver\w*)\b", q):
        only = bool(re.search(r"\b(late|delay\w*)\b", q))
        return _ask(call, "get_supplier_delivery_history", {"only_delayed": only},
                    "delayed order(s)" if only else "sent order(s)")
    if re.search(r"\b(stocktake|discrepanc\w*|variance)\b", q):
        return _ask(call, "get_stocktake_discrepancies", {}, "difference(s) in the latest stocktake")
    if re.search(r"\b(fast\w*|slow\w*|velocity|trend\w*|declin\w*|increas\w*|selling)\b", q):
        sort = "increase"
        if re.search(r"\b(declin\w*|decreas\w*|dropp?\w*|slower|falling)\b", q):
            sort = "decrease"
        elif re.search(r"\b(slowest|slow.moving)\b", q):
            sort = "slowest"
        elif re.search(r"\b(fastest|best)\b", q):
            sort = "fastest"
        days = max(1, _number(q, 7, 90))
        return _ask(call, "get_sales_velocity", {"period_days": days, "sort": sort},
                    f"product(s) compared over {days} days (units per in-stock day)")
    if re.search(r"\b(low stock|running low|out of stock)\b", q):
        return _ask(call, "get_inventory_status", {"only_low_stock": True}, "product(s) low on stock")
    named = re.search(r"\b(?:stock (?:of|for|level of)|how (?:much|many))\s+(.+?)(?:\s+(?:do we have|is there|are there|in stock|left))*$", q)
    if named:
        return _product_stock(call, named.group(1))
    if "stock" in q:
        return _ask(call, "get_inventory_status", {}, "product(s) and their stock")
    return HELP

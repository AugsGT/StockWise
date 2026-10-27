"""Runs one shortage investigation: which tools, in what order, and when it is finished.

The core step is the `investigate_shortage` tool. Further tools are run only when the
question or the evidence calls for them. Every conclusion comes from a rule in code.
"""

import time

from django.conf import settings

from apps.assistant import investigate, planner
from apps.procurement.shortage import CANNOT_TELL, CONTRADICTED, SUPPORTED

COMPLETE, INCOMPLETE = "COMPLETE", "INCOMPLETE"
NEEDS_CLARIFICATION, FAILED = "NEEDS_CLARIFICATION", "FAILED"

# A supplier with this share of late orders is reported. A judgement, not a measurement.
LATE_SUPPLIER_PERCENT = 25
FORECAST_DAYS = 7

# A finding of the core step that calls for a follow-up.
TRIGGERS = {
    "supplier": {"ORDER_OVERDUE", "LATE_DELIVERY", "SHORT_DELIVERY"},
    "expiry": {"STOCK_UNSELLABLE"},
    "forecast": {"DEMAND_UP", "DEMAND_ESTIMATE_LAGS"},
}
DEFINITIONS = {
    "sellable_qty": "Stock that is neither expired nor quarantined.",
    "reorder_point": "The level set on the product at or below which it counts as low.",
    "safety_stock": "The buffer set on the product.",
    "velocity_current": "Units sold divided by the days the product was in stock. Returns are not subtracted.",
    "velocity_previous": "The same measure for the period before.",
    "velocity_recent": "The same measure for the last 7 days.",
    "expected_daily_demand": "The daily demand used for reordering.",
    "days_of_cover": "Sellable stock divided by expected daily demand.",
    "lead_days": "Days from sending an order to delivery, as set for the supplier.",
    "forecast_qty": "Expected demand over the delivery time and the review period.",
    "available_for_formula": "Stock the reorder formula counts, which may differ from sellable stock.",
    "outstanding_qty": "Quantity on sent or approved orders not yet received, including overdue ones.",
    "supplier_delayed_percent": "Share of the supplier's orders first received after the expected date.",
    "in_stock_days": "Days in each period on which the product could be sold.",
    "open_and_draft_qty": "Quantity not yet received on draft, approved and sent orders.",
    "open_order_qty": "Quantity not yet received on this order.",
    "late_delivery": "Orders of this product that first arrived after their expected date.",
    "short_delivery": "Orders of this product that received less than ordered.",
    "unsellable_qty": "Stock that is expired or quarantined.",
    "outflow_qty": "All stock that left in the period, sold or not.",
    "lost_qty": "Stock wasted, disposed of as expired or adjusted down.",
    "stockout_days": "Days that ran out of stock.",
    "lead_time_demand": "Expected demand while a delivery is on its way.",
    "value_at_risk": "Estimated cost of stock that may expire before it sells.",
    "forecast_total": "Expected demand from today over the stated days.",
}


def handle(user, question, call, use_model, trace, client=None):
    """The reply to a shortage question, or None if it is some other question.

    `call(tool, arguments)` returns (result, is_error) and records the call."""
    intake = planner.understand(question, use_model, client=client, trace=trace)
    if intake is None:
        return None
    products = investigate.matching_products(intake["name"])
    if len(products) != 1:
        text = investigate.choose(products) if products else investigate.unknown(intake["name"])
        trace.update(stop_reason="choose_product" if products else "unknown_product")
        trace["investigation"] = {"status": NEEDS_CLARIFICATION, "question": question, "main_finding": text}
        return text
    report = run(question, products[0], intake, call)
    trace.update(stop_reason="investigation", investigation=report)
    return investigate.report(report)


def run(question, product, intake, call):
    started = time.monotonic()
    days, note = planner.window_days(question)
    report = {
        "status": COMPLETE, "question": question, "window_days": days,
        "intake": {"by": intake["by"], "checks": intake["checks"]},
        "product": {"product_id": product.id, "name": product.name, "sku": product.sku},
        "steps": [], "findings": [], "evidence": [], "missing": [], "limitations": [],
        "recommendation": None, "action_proposed": False,
    }

    def step(tool, arguments, why):
        began = time.monotonic()
        result, failed = call(tool, arguments)
        state = "done"
        if failed:
            # Too little history is an answer about the data, not a broken lookup.
            state = "no data" if result["code"] == "INSUFFICIENT_DATA" else "failed"
        report["steps"].append(
            {"tool": tool, "why": why, "state": state, "ms": int((time.monotonic() - began) * 1000)}
        )
        return result, state

    core, state = step(investigate.TOOL, {"product_id": product.id, "days": days}, "Stock, demand and orders")
    if state != "done":
        report.update(status=FAILED, main_finding=core["message"])
        return report

    report.update(
        as_of=core["as_of"], product=core["product"], premise=core["premise"],
        findings=list(core["findings"]), recommendation=core["recommendation"],
        evidence=list(core["evidence"]), limitations=list(core["limitations"]),
        main_finding=core["premise"]["text"],
    )
    if note:
        report["limitations"].append(note)

    for check, why in _selected(core, intake["checks"]):
        if time.monotonic() - started > settings.ASSISTANT_DEADLINE:
            report["status"] = INCOMPLETE
            report["missing"].append(f"The {check} check was not started: out of time.")
            continue
        tool, arguments = _call_for(check, core)
        result, state = step(tool, arguments, why)
        if state == "done":
            READERS[check](report, result)
            continue
        if state == "failed":
            report["status"] = INCOMPLETE
        report["missing"].append(f"The {check} check gave no result: {result['message']}")

    report["missing"] += [f["text"] for f in report["findings"] if f["verdict"] == CANNOT_TELL]
    for entry in report["evidence"]:
        entry["definition"] = DEFINITIONS.get(entry["measure"], "")
    return report


def _selected(core, asked):
    """[(check, why)] in a fixed order. A check that cannot run is left out."""
    supported = {f["code"] for f in core["findings"] if f["verdict"] == SUPPORTED}
    chosen = []
    for check in planner.CHECKS:
        found = supported & TRIGGERS[check]
        if check not in asked and not found:
            continue
        # Only an active product has the figures the follow-ups need.
        if core["product"]["status"] != "ACTIVE" or (check == "supplier" and not core.get("supplier")):
            continue
        why = "The question asks about it" if check in asked else "Because of: " + ", ".join(sorted(found))
        chosen.append((check, why))
    return chosen


def _call_for(check, core):
    product_id = core["product"]["product_id"]
    if check == "supplier":
        return "get_supplier_delivery_history", {"supplier_id": core["supplier"]["supplier_id"], "limit": 10}
    if check == "expiry":
        return "get_expiry_risk", {"product_id": product_id, "min_level": "MEDIUM"}
    return "get_demand_forecast", {"product_id": product_id, "days": FORECAST_DAYS}


def _fact(report, measure, label, value, source, unit=""):
    entry = {
        "id": f"E{len(report['evidence']) + 1}", "measure": measure, "label": label, "value": value,
        "unit": unit, "period": None, "source": source, "refs": [],
    }
    report["evidence"].append(entry)
    return entry["id"]


def _finding(report, code, verdict, text, *evidence):
    report["findings"].append({"code": code, "verdict": verdict, "text": text, "evidence": list(evidence)})


def _supplier(report, result):
    figures = next(iter(result["metrics"]), None)
    if not figures or not figures["enough_data"] or figures["delayed_percent"] is None:
        _finding(report, "SUPPLIER_DELAYS", CANNOT_TELL, "Too few completed orders to judge the supplier.")
        return
    name, percent = figures["supplier_name"], figures["delayed_percent"]
    # The core step may already hold this figure; it is not listed twice.
    evidence = next(
        (e["id"] for e in report["evidence"] if e["measure"] == "supplier_delayed_percent"), None
    ) or _fact(
        report, "supplier_delayed_percent", f"Late orders of {name}, all products", str(percent),
        "get_supplier_delivery_history", "percent",
    )
    verdict = SUPPORTED if float(percent) >= LATE_SUPPLIER_PERCENT else CONTRADICTED
    _finding(report, "SUPPLIER_DELAYS", verdict, f"{percent}% of orders from {name} arrived late.", evidence)


def _expiry(report, result):
    if result["total_count"]:
        evidence = _fact(
            report, "value_at_risk", "Value at risk of expiring", str(result["value_at_risk_total"]),
            "get_expiry_risk",
        )
        _finding(
            report, "EXPIRY_RISK", SUPPORTED,
            f"{result['total_count']} batch(es) may expire before they sell (an estimate).", evidence,
        )
    elif result["products_with_unknown_risk"]:
        _finding(report, "EXPIRY_RISK", CANNOT_TELL, "Too little history to estimate expiry risk.")
    else:
        _finding(report, "EXPIRY_RISK", CONTRADICTED, "No batch is at medium or high risk of expiring unsold.")


def _forecast(report, result):
    source = "forecasting model" if result["source"] == "model" else "average of recent sales"
    _fact(
        report, "forecast_total", f"Expected demand over {FORECAST_DAYS} days ({source})", result["total"],
        "get_demand_forecast", report["product"]["unit"],
    )


READERS = {"supplier": _supplier, "expiry": _expiry, "forecast": _forecast}

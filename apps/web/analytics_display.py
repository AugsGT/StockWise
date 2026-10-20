"""Turns an analytics result into what the templates show. It formats and links figures
that the service calculated; it calculates none of its own."""

from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlencode

from django.urls import reverse

from apps.analytics.service import FIELDS
from apps.catalog.models import Product
from apps.suppliers.models import Supplier
from apps.web import charts
from apps.web.templatetags.ui import words

NUMERIC = {"money", "quantity", "percent", "count", "ratio", "cost", "days"}
WORD_COLUMNS = {"trend", "unusual", "status"}
# The columns shown when a question does not choose its own. Those missing from a result are skipped.
DEFAULT_COLUMNS = {
    "sales": [
        "date", "week_start", "month_start", "weekday", "hour", "name", "units", "net_revenue",
        "gross_profit", "margin_pct", "previous_net_revenue", "change", "change_pct", "trend", "unusual",
    ],
    "baskets": ["name", "other_name", "sales_together", "share_of_first_pct", "share_of_other_pct", "lift"],
    "inventory_value": [
        "name", "quantity", "stock_value", "share_pct", "sellable_value", "held_value", "unexpired_value",
        "expired_value",
    ],
    "inventory_performance": [
        "name", "category", "products", "sellable_qty", "stock_value", "units", "cogs", "turns",
        "days_since_sale", "days_of_cover", "stockout_days", "loss_value",
    ],
    "procurement": [
        "month_start", "supplier_name", "name", "quantity", "purchase_value", "outstanding_value", "receipts",
        "orders", "share_pct", "avg_unit_cost", "previous_avg_unit_cost", "avg_cost_change_pct", "change",
        "change_pct",
    ],
}
STATUS_TEXT = {
    "complete": "", "partial": "Incomplete data", "includes_estimates": "Includes estimates",
    "not_recorded": "No data recorded",
}
LABEL_COLUMNS = ["date", "week_start", "month_start", "weekday", "hour", "supplier_name", "name"]


def label(key):
    if key in FIELDS:
        return FIELDS[key][0]
    base = key.removeprefix("previous_")
    return f"Earlier: {FIELDS[base][0].lower()}" if base in FIELDS else words(key)


def shown(value, unit, key=""):
    """A figure as text for people."""
    if value is None:
        return "-"
    if key in WORD_COLUMNS:
        return words(value)
    if unit == "money":
        return f"{Decimal(value):,.2f}"
    if unit == "cost":
        return f"{Decimal(value):,.4f}"
    if unit == "quantity":
        return f"{Decimal(value):,.3f}".rstrip("0").rstrip(".")
    if unit == "count":
        return f"{int(value):,}"
    return str(value)


def _signed(text):
    return text if text.startswith("-") else f"+{text}"


def change_text(entry, unit):
    """How a total moved against the earlier period, or why no change is given."""
    if entry.get("change_pct") is not None:
        return f"{_signed(entry['change_pct'])}%"
    if entry.get("change") is not None:
        suffix = " points" if unit == "percent" else ""
        return f"{_signed(shown(entry['change'], unit))}{suffix}"
    return f"No change given: {entry['change_note']}" if entry.get("change_note") else ""


def total(result, key):
    """One headline figure."""
    entry = result["totals"][key]
    unit = FIELDS[key][1]
    return {
        "label": label(key), "value": shown(entry["value"], unit),
        "compared": "previous" in entry,
        "previous": shown(entry.get("previous"), unit), "change": change_text(entry, unit),
    }


def link(name, **params):
    return f"{reverse(name)}?{urlencode({k: v for k, v in params.items() if v not in (None, '')})}"


def _span(item, result):
    """The dates a row stands for."""
    if "date" in item:
        return item["date"], item["date"]
    period = result["period"]
    if "week_start" in item:
        first = date.fromisoformat(item["week_start"])
        last = first + timedelta(days=6)
    elif "month_start" in item:
        first = date.fromisoformat(item["month_start"])
        last = (first + timedelta(days=31)).replace(day=1) - timedelta(days=1)
    else:
        return period["from"], period["to"]
    # Only the part of the week or month that is inside the period.
    return max(str(first), period["from"]), min(str(last), period["to"])


def _url(key, item, result):
    if key == "name" and "product_id" in item:
        return reverse("product-detail", args=[item["product_id"]])
    if key == "other_name":
        return reverse("product-detail", args=[item["other_product_id"]])
    if key == "supplier_name":
        return reverse("supplier-detail", args=[item["supplier_id"]])
    if key == "name" and "category_id" in item:
        question = "sales_top" if result["report"] == "sales" else "stock_slow"
        period = result["period"] or {}
        custom = period.get("name") == "custom"
        return link(
            "analytics", question=question, category=item["name"], period=period.get("name"),
            **{"from": period.get("from") if custom else None, "to": period.get("to") if custom else None},
        )
    if result["report"] == "sales" and key in ("date", "week_start", "month_start"):
        first, last = _span(item, result)
        return link("sale-list", **{"from": first, "to": last})
    return None


def _more(item, result):
    """A link from a product row to the records behind it."""
    if "product_id" not in item or not result["period"]:
        return None
    if result["report"] == "sales":
        first, last = _span(item, result)
        return {"text": "Receipts", "url": link(
            "sale-list", product=item["product_id"], **{"from": first, "to": last}
        )}
    if result["report"] == "procurement":
        return {"text": "Cost history", "url": link("analytics", question="buy_history",
                                                     product=item["product_id"])}
    return None


def _table(result, wanted):
    units = {column["key"]: column["unit"] for column in result["columns"]}
    keys = [key for key in wanted if key in units]
    rows = []
    for item in result["items"]:
        cells = [
            {"text": shown(item.get(key), units[key], key), "numeric": units[key] in NUMERIC,
             "url": _url(key, item, result)}
            for key in keys
        ]
        rows.append({"cells": cells, "more": _more(item, result)})
    return {
        "columns": [{"label": label(key), "numeric": units[key] in NUMERIC} for key in keys],
        "rows": rows, "more": any(row["more"] for row in rows),
    }


def _plain_table(rows):
    if not rows:
        return None
    keys = list(rows[0])
    return {
        "columns": [{"label": label(key), "numeric": FIELDS.get(key, ("", ""))[1] in NUMERIC} for key in keys],
        "rows": [
            [{"text": shown(row[key], FIELDS.get(key, ("", "text"))[1], key),
              "numeric": FIELDS.get(key, ("", ""))[1] in NUMERIC} for key in keys]
            for row in rows
        ],
    }


def _chart(title, result, spec):
    """`spec` is (kind, value column) or ("bars", value column, earlier column)."""
    if spec is None or not result["items"]:
        return None
    kind, column = spec[0], spec[1]
    units = {c["key"]: c["unit"] for c in result["columns"]}
    if column not in units:
        return None
    rows = []
    for item in result["items"]:
        names = [str(item[key]) for key in LABEL_COLUMNS if item.get(key) is not None]
        text = shown(item.get(column), units[column])
        if kind == "line":
            rows.append((names[0], item.get(column), text))
        else:
            earlier = item.get(spec[2]) if len(spec) > 2 else None
            rows.append((" · ".join(names), item.get(column), text, earlier, shown(earlier, units[column])))
    heading = f"{title}: {label(column)}"
    return charts.line(heading, rows) if kind == "line" else charts.bars(heading, rows)


def _filters(filters):
    """The filters as (label, value), with names in place of record numbers."""
    shown_filters = []
    for key, value in filters.items():
        if key in ("product_ids", "product_id"):
            ids = value if isinstance(value, list) else [value]
            names = Product.objects.filter(id__in=ids).order_by("name").values_list("name", flat=True)
            shown_filters.append(("Product", ", ".join(names)))
        elif key == "supplier_id":
            shown_filters.append(("Supplier", Supplier.objects.get(id=value).name))
        else:
            shown_filters.append((words(key), value))
    return shown_filters


def present(result, title, columns=None, chart=None):
    period, earlier = result["period"], result["comparison"]
    status = result["quality"]["status"]
    return {
        "title": title,
        "status": STATUS_TEXT[status],
        "empty": status == "not_recorded",
        "observations": result.get("observations", []),
        "totals": [total(result, key) for key in result["totals"]],
        "compared": earlier is not None,
        "table": _table(result, columns or DEFAULT_COLUMNS[result["report"]]),
        "grouped": result.get("group_by") != "none",
        "chart": _chart(title, result, chart),
        "by_status": _plain_table(result.get("by_status")),
        "distribution": _plain_table(result.get("distribution")),
        "shown": len(result["items"]), "total_count": result["total_count"], "truncated": result["truncated"],
        "period": period, "comparison": earlier,
        "filters": _filters(result["filters"]),
        "definitions": [(label(key), text) for key, text in result["definitions"].items()],
        "notes": result["quality"]["notes"],
        "currency": result["currency"], "as_of": result["as_of"][:16].replace("T", " "),
        "timezone": result["timezone"], "synthetic": result["data_source"] != "STORE",
    }

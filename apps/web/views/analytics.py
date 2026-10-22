"""The Business analytics page: ready-made questions, read-only."""

from urllib.parse import urlencode

from django.shortcuts import render

from apps.analytics import periods
from apps.analytics import service as reports
from apps.assistant import chat
from apps.catalog.models import Product
from apps.web import analytics_display as display
from apps.web import guided
from apps.web.helpers import attempt, page

HEADLINE = ["net_revenue", "gross_profit", "margin_pct", "transactions", "avg_transaction_value"]
PERIOD_PARAMS = ["period", "compare", "from", "to"]
RELATED = {
    "Sales": [("report", "sales", "Sales report")],
    "Profit": [],
    "Stock": [
        ("expiring", None, "Expiring batches"), ("replenishment", None, "What to reorder"),
        ("report", "valuation", "Valuation report"), ("report", "wastage", "Wastage report"),
    ],
    "Purchasing": [("order-list", None, "Purchase orders"), ("report", "purchases", "Purchases report")],
    "Baskets": [],
}


@page("reports.view")
def analytics(request):
    params = request.GET
    chosen = guided.QUESTIONS.get(params.get("question", ""))
    kept = {name: params[name] for name in PERIOD_PARAMS if params.get(name)}
    ok, choice = attempt(request, lambda: guided.read_choice(params))
    headline, sections = None, []
    if ok:
        ok, result = attempt(request, lambda: reports.sales_report(
            request.user, **guided.compared(choice)
        ))
        if ok:
            headline = {
                "cards": [display.total(result, key) for key in HEADLINE],
                "period": result["period"], "comparison": result["comparison"],
                "status": display.STATUS_TEXT[result["quality"]["status"]], "currency": result["currency"],
            }
    needs_product = chosen is not None and chosen.needs_product and (ok and choice["product_id"] is None)
    if ok and chosen and not needs_product:
        answered, answer = attempt(request, lambda: chosen.answer(request.user, choice))
        if answered:
            sections = [
                display.present(s["result"], s["title"], s["columns"], s["chart"]) for s in answer
            ]

    unanswered = chosen is not None and not needs_product and not sections

    def address(key):
        return f"?{urlencode({'question': key, **kept})}"

    topics = [
        {"name": topic, "questions": [
            {"text": q.text, "url": address(q.key), "current": q is chosen}
            for q in guided.QUESTIONS.values() if q.topic == topic
        ]}
        for topic in guided.TOPICS
    ]
    return render(request, "analytics/page.html", {
        "question": chosen, "topics": topics, "headline": headline, "sections": sections,
        "follow": [
            {"text": guided.QUESTIONS[key].text, "url": address(key)} for key in (chosen.follow if chosen else ())
        ],
        "related": RELATED[chosen.topic] if chosen else [],
        "period_names": periods.NAMES, "choice": choice if ok else {},
        "from": params.get("from", ""), "to": params.get("to", ""),
        "category": params.get("category", ""), "product": params.get("product", ""),
        "products": Product.objects.order_by("name") if chosen and chosen.needs_product else None,
        "needs_product": needs_product, "unanswered": unanswered,
        "mode": chat.provider(), "may_ask": request.user.can("assistant.use"),
    })

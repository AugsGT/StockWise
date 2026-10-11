"""Sales, expiry, procurement, stocktaking, reports and forecasts."""

from datetime import timedelta
from typing import Optional

from ninja import Router, Status
from ninja.security import django_auth

from apps.accounts.roles import require
from apps.analytics import queries as analytics
from apps.api import serializers as show
from apps.api.base import Input, idempotency_key
from apps.api.stock import ReasonIn, page_of
from apps.core import clock, values
from apps.core.errors import get_or_404
from apps.expiry import services as expiry
from apps.expiry.models import ExpiryAlert
from apps.forecasting import demand
from apps.forecasting.models import ModelRun
from apps.procurement import queries as procurement_queries
from apps.procurement import replenishment
from apps.procurement import services as orders
from apps.procurement.models import ReplenishmentRun
from apps.sales import returns, services as sales
from apps.sales.models import Sale
from apps.stocktake import services as stocktake
from apps.stocktake.models import StocktakeSession

router = Router()


def date_range(start, end, default_days=30):
    end = values.parse_date(end, "end") or clock.today()
    start = values.parse_date(start, "start") or end - timedelta(days=default_days - 1)
    return start, end


# ---------------------------------------------------------------- sales
class CartLineIn(Input):
    product_id: int
    qty: str
    discount: str = ""
    expected_price: str = ""


class PaymentIn(Input):
    method: str
    amount: str
    reference: str = ""


class QuoteIn(Input):
    lines: list[CartLineIn]


class CheckoutIn(QuoteIn):
    payments: list[PaymentIn] = []


@router.post("/sales/quote", tags=["sales"])
def quote(request, body: QuoteIn):
    result = sales.quote(request.user, body.dict()["lines"])
    result["lines"] = [
        {"product_id": line["product"].id, "name": line["product"].name, "qty": line["qty"],
         "unit_price": line["unit_price"], "discount": line["discount"], "tax_amount": line["tax_amount"],
         "line_total": line["line_total"]}
        for line in result["lines"]
    ]
    return result


def _sale(user, sale_id):
    return show.sale(sales.get_sale(user, sale_id))


@router.post("/sales", tags=["sales"], response={201: dict})
def checkout(request, body: CheckoutIn):
    data = body.dict()
    sale = sales.checkout(
        request.user, lines=data["lines"], payments=data["payments"], idempotency_key=idempotency_key(request)
    )
    result = _sale(request.user, sale.id)
    result["change"] = sales.change_given(sales.get_sale(request.user, sale.id))
    return Status(201, result)


@router.get("/sales", tags=["sales"])
def list_sales(request, q: str = "", start: str = "", end: str = "", page: int = 1):
    require(request.user, "sales.view")
    result = Sale.objects.select_related("cashier").prefetch_related(
        "lines__product", "lines__allocations__batch", "payments"
    )
    if q:
        result = result.filter(receipt_number__icontains=q.replace("\x00", ""))
    if start or end:
        result = result.filter(business_date__range=date_range(start, end))
    return page_of(result, page, show.sale)


@router.get("/sales/{sale_id}", tags=["sales"])
def get_sale(request, sale_id: int):
    return _sale(request.user, sale_id)


@router.post("/sales/{sale_id}/cancel", tags=["sales"])
def cancel_sale(request, sale_id: int, body: ReasonIn):
    sales.cancel_sale(request.user, sale_id, body.reason)
    return _sale(request.user, sale_id)


class ReturnLineIn(Input):
    sale_line_id: int
    qty: str
    disposition: str
    allocation_id: Optional[int] = None
    intact: bool = False
    note: str = ""


class ReturnIn(Input):
    lines: list[ReturnLineIn]
    reason: str
    refund_method: str
    refund_reference: str = ""


@router.post("/sales/{sale_id}/returns", tags=["sales"], response={201: dict})
def create_return(request, sale_id: int, body: ReturnIn):
    row = returns.create_return(
        request.user, sale_id, idempotency_key=idempotency_key(request), **body.dict()
    )
    return Status(201, show.sale_return(row))


# ---------------------------------------------------------------- expiry
@router.get("/expiry/alerts", tags=["expiry"])
def alerts(request, status: str = "OPEN", page: int = 1):
    require(request.user, "stock.view")
    result = ExpiryAlert.objects.select_related("batch__product").filter(status=status)
    return page_of(result, page, show.alert)


class DecisionIn(Input):
    decision: str
    note: str = ""


@router.post("/expiry/alerts/{alert_id}/decision", tags=["expiry"])
def decide_alert(request, alert_id: int, body: DecisionIn):
    return show.alert(expiry.decide(request.user, alert_id, body.decision, body.note))


@router.get("/expiry/risk", tags=["expiry"])
def risk(request, product_id: int):
    require(request.user, "stock.view")
    result = expiry.risk_for_products([product_id])
    return {"product_id": product_id, "estimate": True,
            "batches": [{"batch_id": batch_id, **data} for batch_id, data in result.items()]}


# ---------------------------------------------------------------- purchasing
class OrderLineIn(Input):
    product_id: int
    qty: str
    unit_cost: str = ""


class OrderIn(Input):
    supplier_id: int
    lines: list[OrderLineIn]
    note: str = ""


class OrderChangeIn(Input):
    version: int
    lines: list[OrderLineIn]
    note: str = ""


class VersionIn(Input):
    version: int


class SubmitIn(Input):
    expected_date: str


class ConfirmIn(Input):
    expected_date: str = ""


class CloseIn(Input):
    reason: str = ""


def _order(order_id):
    return show.order(get_or_404(procurement_queries.orders(), id=order_id))


@router.get("/purchase-orders", tags=["purchasing"])
def list_orders(request, status: str = "", supplier_id: Optional[int] = None, page: int = 1):
    require(request.user, "po.view")
    return page_of(procurement_queries.orders(status, supplier_id), page, show.order)


@router.get("/purchase-orders/{order_id}", tags=["purchasing"])
def get_order(request, order_id: int):
    require(request.user, "po.view")
    return _order(order_id)


@router.post("/purchase-orders", tags=["purchasing"], response={201: dict})
def create_order(request, body: OrderIn):
    data = body.dict()
    order = orders.create_order(request.user, idempotency_key=idempotency_key(request), **data)
    return Status(201, _order(order.id))


@router.patch("/purchase-orders/{order_id}", tags=["purchasing"])
def update_order(request, order_id: int, body: OrderChangeIn):
    orders.update_order(request.user, order_id, **body.dict())
    return _order(order_id)


@router.post("/purchase-orders/{order_id}/approve", tags=["purchasing"], auth=django_auth)
def approve_order(request, order_id: int, body: VersionIn):
    orders.approve(request.user, order_id, body.version)
    return _order(order_id)


@router.post("/purchase-orders/{order_id}/reopen", tags=["purchasing"])
def reopen_order(request, order_id: int):
    orders.reopen(request.user, order_id)
    return _order(order_id)


@router.post("/purchase-orders/{order_id}/submit", tags=["purchasing"], auth=django_auth)
def submit_order(request, order_id: int, body: SubmitIn):
    """Records that the order was sent outside the system. Nothing is transmitted."""
    orders.mark_submitted(request.user, order_id, body.expected_date)
    return _order(order_id)


@router.post("/purchase-orders/{order_id}/confirm", tags=["purchasing"])
def confirm_order(request, order_id: int, body: ConfirmIn):
    orders.confirm(request.user, order_id, body.expected_date)
    return _order(order_id)


@router.post("/purchase-orders/{order_id}/cancel", tags=["purchasing"])
def cancel_order(request, order_id: int, body: ReasonIn):
    orders.cancel(request.user, order_id, body.reason)
    return _order(order_id)


@router.post("/purchase-orders/{order_id}/close", tags=["purchasing"])
def close_order(request, order_id: int, body: CloseIn):
    orders.close(request.user, order_id, body.reason)
    return _order(order_id)


def _run(run_id):
    run = get_or_404(ReplenishmentRun.objects, id=run_id)
    rows = run.recommendations.select_related("product", "supplier")
    return {"id": run.id, "created_at": run.created_at, "parameters": run.parameters,
            "recommendations": [show.recommendation(r) for r in rows]}


@router.post("/replenishment/runs", tags=["purchasing"], response={201: dict})
def run_replenishment(request):
    run = replenishment.run(request.user, idempotency_key(request))
    return Status(201, _run(run.id))


@router.get("/replenishment/runs/{run_id}", tags=["purchasing"])
def get_run(request, run_id: int):
    require(request.user, "po.manage")
    return _run(run_id)


class SelectionIn(Input):
    recommendation_id: int
    qty: str


class DraftsIn(Input):
    selections: list[SelectionIn]


@router.post("/replenishment/runs/{run_id}/orders", tags=["purchasing"])
def create_drafts(request, run_id: int, body: DraftsIn):
    chosen = {item.recommendation_id: item.qty for item in body.selections}
    created, skipped = replenishment.create_drafts(request.user, run_id, chosen)
    return {"orders": [_order(order.id) for order in created], "skipped": skipped}


# ---------------------------------------------------------------- stocktaking
def _stocktake(user, session_id):
    query = StocktakeSession.objects.prefetch_related("lines__product", "lines__batch")
    return show.stocktake(get_or_404(query, id=session_id), user)


class StocktakeIn(Input):
    name: str
    category_id: Optional[int] = None


class CountIn(Input):
    line_id: int
    qty: str


class CountsIn(Input):
    counts: list[CountIn]


class FoundIn(Input):
    product_id: int
    batch_number: str
    qty: str
    expiry_date: str = ""


class LineDecisionIn(Input):
    line_id: int
    decision: str
    reason: str = ""


class DecisionsIn(Input):
    decisions: list[LineDecisionIn]


@router.get("/stocktakes", tags=["stocktake"])
def list_stocktakes(request, page: int = 1):
    require(request.user, "stocktake.count")
    return page_of(StocktakeSession.objects.all(), page, lambda session: {
        "id": session.id, "name": session.name, "status": session.status, "started_at": session.started_at,
    })


@router.post("/stocktakes", tags=["stocktake"], response={201: dict})
def start_stocktake(request, body: StocktakeIn):
    session = stocktake.start(request.user, body.name, body.category_id)
    return Status(201, _stocktake(request.user, session.id))


@router.get("/stocktakes/{session_id}", tags=["stocktake"])
def get_stocktake(request, session_id: int):
    require(request.user, "stocktake.count")
    return _stocktake(request.user, session_id)


@router.post("/stocktakes/{session_id}/counts", tags=["stocktake"])
def enter_counts(request, session_id: int, body: CountsIn):
    stocktake.count(request.user, session_id, {c.line_id: c.qty for c in body.counts})
    return _stocktake(request.user, session_id)


@router.post("/stocktakes/{session_id}/found", tags=["stocktake"])
def add_found(request, session_id: int, body: FoundIn):
    stocktake.add_found_batch(request.user, session_id, **body.dict())
    return _stocktake(request.user, session_id)


@router.post("/stocktakes/{session_id}/submit", tags=["stocktake"])
def submit_stocktake(request, session_id: int):
    stocktake.submit(request.user, session_id)
    return _stocktake(request.user, session_id)


@router.post("/stocktakes/{session_id}/decisions", tags=["stocktake"])
def review_stocktake(request, session_id: int, body: DecisionsIn):
    stocktake.decide(request.user, session_id, {d.line_id: (d.decision, d.reason) for d in body.decisions})
    return _stocktake(request.user, session_id)


@router.post("/stocktakes/{session_id}/approve", tags=["stocktake"])
def approve_stocktake(request, session_id: int):
    _, recount = stocktake.approve(request.user, session_id)
    return {**_stocktake(request.user, session_id), "sent_for_recount": [line.id for line in recount]}


@router.post("/stocktakes/{session_id}/cancel", tags=["stocktake"])
def cancel_stocktake(request, session_id: int):
    stocktake.cancel(request.user, session_id)
    return _stocktake(request.user, session_id)


# ---------------------------------------------------------------- reports and forecasts
@router.get("/reports/sales", tags=["reports"])
def sales_report(request, start: str = "", end: str = "", period: str = "day"):
    require(request.user, "reports.view")
    values.choice(period, "period", list(analytics.PERIODS))
    start, end = date_range(start, end)
    return {"start": start, "end": end, "rows": analytics.sales_summary(start, end, period)}


@router.get("/reports/velocity", tags=["reports"])
def velocity_report(request, days: int = 28):
    require(request.user, "reports.view")
    result = analytics.velocity(values.parse_int(days, "days", minimum=1, maximum=365))
    result["rows"] = [
        {"product_id": r["product"].id, "product": r["product"].name, "units": r["units"],
         "per_day": r["per_day"], "revenue": r["revenue"], "returned": r["returned"]}
        for r in result["rows"]
    ]
    return result


@router.get("/reports/valuation", tags=["reports"])
def valuation_report(request):
    require(request.user, "reports.view")
    return analytics.valuation()


@router.get("/reports/wastage", tags=["reports"])
def wastage_report(request, start: str = "", end: str = ""):
    require(request.user, "reports.view")
    start, end = date_range(start, end)
    result = analytics.wastage(start, end)
    return {"start": start, "end": end, "total": result["total"], "expiry_loss": result["expiry_loss"],
            "by_reason": dict(result["by_reason"])}


@router.get("/forecasts", tags=["forecasting"])
def forecast(request, product_id: int, days: int = 7):
    require(request.user, "forecast.view")
    days = values.parse_int(days, "days", minimum=1, maximum=14)
    expected = demand.for_products([product_id])[product_id]
    return {"product_id": product_id, "days": days, "source": expected.source,
            "quantity": expected.over(days), "estimate": True}


@router.get("/model-runs", tags=["forecasting"])
def model_runs(request, page: int = 1):
    require(request.user, "forecast.view")
    fields = ("id", "model_name", "version", "data_source", "status", "trained_at", "data_from", "data_to", "metrics")
    return page_of(ModelRun.objects.all(), page, lambda run: {f: getattr(run, f) for f in fields})


@router.get("/me", tags=["account"])
def me(request):
    return show.user(request.user)

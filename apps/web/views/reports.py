"""Reports and forecasts."""

import json
from datetime import timedelta

from django.conf import settings
from django.shortcuts import redirect, render

from apps.analytics import queries
from apps.catalog.models import Product
from apps.core import clock
from apps.core.errors import ServiceError, get_or_404
from apps.core.values import parse_date
from apps.forecasting import demand, services as forecasting_services
from apps.forecasting.models import ModelRun
from apps.web.helpers import act, page, paginate

REPORTS = {
    "sales": "Sales and returns",
    "velocity": "Sales velocity",
    "valuation": "Stock value",
    "wastage": "Wastage and expiry loss",
    "stockouts": "Stockouts",
    "expiry": "Expiring value and depleted batches",
    "purchases": "Purchases by supplier",
    "forecast": "Forecast against actual",
}


def _date(request, name, default):
    try:
        return parse_date(request.GET.get(name), name) or default
    except ServiceError:
        return default


@page("reports.view")
def report(request, name="sales"):
    if name not in REPORTS:
        return redirect("reports")
    end = _date(request, "end", clock.today())
    start = _date(request, "start", end - timedelta(days=29))
    start = max(start, end - timedelta(days=730))
    period = request.GET.get("period", "day")
    period = period if period in queries.PERIODS else "day"
    context = {
        "reports": REPORTS, "name": name, "title": REPORTS[name], "start": start, "end": end,
        "period": period, "periods": list(queries.PERIODS), "currency": settings.CURRENCY,
        "ranged": name in ("sales", "wastage", "stockouts", "purchases"),
    }
    if name == "sales":
        context["rows"] = queries.sales_summary(start, end, period)
    elif name == "velocity":
        data = queries.velocity()
        context.update(data=data, best=data["rows"][:20], slow=list(reversed(data["rows"]))[:20])
    elif name == "valuation":
        context["data"] = queries.valuation()
    elif name == "wastage":
        context["data"] = queries.wastage(start, end)
    elif name == "stockouts":
        context["rows"] = queries.stockouts(start, end)
    elif name == "expiry":
        context.update(data=queries.expiring_value(30), depleted=queries.depleted_batches(100))
    elif name == "purchases":
        context["rows"] = queries.purchase_history(start, end)
    else:
        context["data"] = queries.forecast_accuracy()
    return render(request, "reports/report.html", context)


@page("forecast.view")
def forecasting(request):
    products = paginate(request, Product.objects.filter(status=Product.ACTIVE).select_related("unit"))
    expected = demand.for_products([p.id for p in products])
    rows = [
        {"product": p, "source": expected[p.id].source, "week": expected[p.id].over(7),
         "fortnight": expected[p.id].over(14)}
        for p in products
    ]
    runs = list(ModelRun.objects.all()[:20])
    return render(request, "reports/forecasting.html", {
        "page": products, "rows": rows, "runs": runs, "active": ModelRun.objects.filter(status=ModelRun.ACTIVE).first(),
        "monitoring": forecasting_services.monitoring(),
    })


@page("forecast.view")
def model_run(request, run_id):
    run = get_or_404(ModelRun.objects, id=run_id)
    if request.method == "POST":
        return act(
            request, lambda: forecasting_services.retire(request.user, run.id),
            "Model switched off. The moving average is in use.", "model-run", run.id,
        )
    return render(request, "reports/model_run.html", {
        "run": run, "metrics": json.dumps(run.metrics, indent=2),
        "parameters": json.dumps(run.parameters, indent=2),
    })

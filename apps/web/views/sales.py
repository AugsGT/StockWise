"""Point of sale, receipts, history, cancellation and returns."""

from django.conf import settings
from django.shortcuts import redirect, render

from apps.catalog.models import Product
from apps.core import clock
from apps.core.values import parse_date
from apps.core.errors import ServiceError
from apps.sales import returns, services as sales
from apps.sales.models import Payment, Sale, SaleLine, SaleReturnLine
from apps.web.helpers import act, attempt, new_key, page, paginate, query_string


@page("sales.sell")
def pos(request):
    return render(request, "sales/pos.html", {
        "currency": settings.CURRENCY, "methods": Payment.METHODS,
    })


@page("sales.view")
def sale_list(request):
    result = Sale.objects.select_related("cashier")
    number = request.GET.get("q", "").strip().replace("\x00", "")
    if number:
        result = result.filter(receipt_number__icontains=number)
    dates = {}
    for name, condition in (("date", "business_date"), ("from", "business_date__gte"), ("to", "business_date__lte")):
        try:
            chosen = parse_date(request.GET.get(name), "date")
        except ServiceError:
            chosen = None
        if chosen:
            dates[name] = str(chosen)
            result = result.filter(**{condition: chosen})
    # Reached from the analytics page: the sales that contain one product.
    product = None
    number_text = request.GET.get("product", "")
    if number_text.isdecimal() and len(number_text) < 18:
        product = Product.objects.filter(id=int(number_text)).first()
    if product:
        result = result.filter(id__in=SaleLine.objects.filter(product=product).values("sale_id"))
    return render(request, "sales/list.html", {
        "page": paginate(request, result), "q": number, "dates": dates, "product": product,
        "query": query_string(request),
    })


@page("sales.view")
def sale_detail(request, sale_id):
    sale = sales.get_sale(request.user, sale_id)
    if request.method == "POST":
        return act(
            request, lambda: sales.cancel_sale(request.user, sale.id, request.POST.get("reason")),
            "Sale cancelled. Refund the customer.", "sale-detail", sale.id,
        )
    context = sales.receipt_context(sale)
    context["may_cancel"] = (
        sale.status == Sale.COMPLETED and sale.business_date == clock.today()
        and not sale.returns.all() and request.user.can("sales.cancel")
    )
    return render(request, "sales/detail.html", context)


@page("sales.view")
def receipt(request, sale_id):
    return render(request, "sales/receipt.html", sales.receipt_context(sales.get_sale(request.user, sale_id)))


@page("sales.return")
def sale_return(request, sale_id):
    sale = sales.get_sale(request.user, sale_id)
    key = new_key()
    if request.method == "POST":
        data = request.POST
        key = data.get("key", "")
        lines = []
        for line in sale.lines.all():
            quantity = data.get(f"qty-{line.id}", "").strip()
            if quantity:
                lines.append({
                    "sale_line_id": line.id, "qty": quantity,
                    "disposition": data.get(f"disposition-{line.id}", ""),
                    "allocation_id": data.get(f"allocation-{line.id}", ""),
                    "intact": data.get(f"intact-{line.id}", ""),
                    "note": data.get(f"note-{line.id}", ""),
                })
        ok, result = attempt(request, lambda: returns.create_return(
            request.user, sale.id, lines=lines, reason=data.get("reason"),
            refund_method=data.get("refund_method"), refund_reference=data.get("refund_reference"),
            idempotency_key=key,
        ))
        if ok:
            attempt(request, lambda: None, f"Return {result.number} recorded. Refund {result.refund_total}.")
            return redirect("sale-detail", sale.id)
    left = returns.returnable(sale)
    rows = []
    for line in sale.lines.all():
        batches = [(a, left[a.id]) for a in line.allocations.all() if left[a.id] > 0]
        rows.append({
            "line": line, "left": sum((q for _, q in batches), 0), "batches": batches,
            "qty": request.POST.get(f"qty-{line.id}", ""),
            "note": request.POST.get(f"note-{line.id}", ""),
        })
    return render(request, "sales/return.html", {
        "sale": sale, "rows": rows, "key": key, "methods": Payment.METHODS,
        "dispositions": SaleReturnLine.DISPOSITIONS, "reason": request.POST.get("reason", ""),
    })

"""Products, reference lists and suppliers."""

from django.shortcuts import redirect, render

from apps.accounts.roles import require
from apps.catalog import queries, services as catalog
from apps.catalog.models import Brand, Category, Product, TaxRate, Unit
from apps.core.errors import get_or_404
from apps.inventory import queries as stock
from apps.procurement import queries as procurement
from apps.suppliers import services as suppliers
from apps.suppliers.models import Supplier, SupplierProduct
from apps.web.helpers import act, attempt, choices, field, page, paginate, posted, query_string

LINK_FIELDS = ["supplier_sku", "unit_cost", "lead_time_days", "min_order_qty", "order_multiple", "is_preferred"]


@page("catalog.view")
def product_list(request):
    query = request.GET.get("q", "")
    status = request.GET.get("status", "")
    status = status if status in Product.STATUSES else ""
    current = paginate(request, queries.search(query, status or None))
    return render(request, "catalog/products.html", {
        "page": current, "rows": stock.stock_rows(current), "q": query, "status": status,
        "statuses": Product.STATUSES, "query": query_string(request),
    })


def _product_fields(values):
    get = values.get
    return [
        field("sku", "SKU", value=get("sku"), required=True),
        field("name", "Name", value=get("name"), required=True),
        field("category_id", "Category", value=get("category_id"), options=choices(Category.objects.all())),
        field("brand_id", "Brand", value=get("brand_id"), options=choices(Brand.objects.all(), "No brand")),
        field("unit_id", "Unit", value=get("unit_id"), options=choices(Unit.objects.all())),
        field("tax_rate_id", "Tax rate", value=get("tax_rate_id"), options=choices(TaxRate.objects.all())),
        field("sell_price", "Selling price", "number", get("sell_price"), required=True),
        field("default_cost", "Default cost", "number", get("default_cost")),
        field("safety_stock", "Safety stock", "number", get("safety_stock")),
        field("reorder_point", "Reorder point", "number", get("reorder_point")),
        field("min_shelf_life_days", "Minimum shelf life on receipt (days)", "number", get("min_shelf_life_days")),
        field("tracks_expiry", "Has an expiry date", "checkbox", get("tracks_expiry")),
        field("restock_returns", "Returned items may be sold again", "checkbox", get("restock_returns")),
    ]


@page("catalog.manage")
def product_new(request):
    values = {"tracks_expiry": True}
    if request.method == "POST":
        values = posted(request, catalog.PRODUCT_FIELDS)
        barcode = request.POST.get("barcode", "").strip()
        ok, product = attempt(
            request,
            lambda: catalog.create_product(request.user, values, [barcode] if barcode else []),
            "Product created as inactive. Link a supplier, then activate it.",
        )
        if ok:
            return redirect("product-detail", product.id)
    fields = _product_fields(values)
    fields.insert(2, field("barcode", "Barcode (more can be added later)", value=request.POST.get("barcode", "")))
    return render(request, "simple_form.html", {"title": "New product", "fields": fields, "back": "product-list"})


@page("catalog.view")
def product_detail(request, product_id):
    product = get_or_404(queries.products(), id=product_id)
    if request.method == "POST":
        require(request.user, "catalog.manage")
        what = request.POST.get("what")
        actions = {
            "status": (lambda: catalog.set_status(request.user, product.id, request.POST.get("status")),
                       "Status changed."),
            "barcode": (lambda: catalog.add_barcode(request.user, product.id, request.POST.get("barcode")),
                        "Barcode added."),
            "remove-barcode": (
                lambda: catalog.remove_barcode(request.user, product.id, request.POST.get("barcode_id")),
                "Barcode removed."),
            "link": (lambda: suppliers.link_product(
                request.user, request.POST.get("supplier_id"), product.id, **posted(request, LINK_FIELDS)),
                "Supplier saved."),
            "unlink": (lambda: suppliers.unlink_product(request.user, request.POST.get("link_id")),
                       "Supplier removed."),
        }
        if what in actions:
            return act(request, *actions[what], "product-detail", product.id)
    context = {"product": product, "statuses": Product.STATUSES}
    if request.user.can("stock.view"):
        context["stock"] = stock.stock_rows([product])[0]
        context["batches"] = stock.batches(product.id)
        context["links"] = product.supplier_links.select_related("supplier")
    if request.user.can("suppliers.manage"):
        context["link_fields"] = [
            field("supplier_id", "Supplier", options=choices(Supplier.objects.filter(is_active=True))),
            field("unit_cost", "Unit cost", "number", product.default_cost, required=True),
            field("supplier_sku", "Supplier's code"),
            field("lead_time_days", "Lead time (days)", "number"),
            field("min_order_qty", "Minimum order", "number", "0"),
            field("order_multiple", "Order multiple (pack size)", "number", "1"),
            field("is_preferred", "Preferred supplier", "checkbox", True),
        ]
    return render(request, "catalog/product.html", context)


@page("catalog.manage")
def product_edit(request, product_id):
    product = get_or_404(queries.products(), id=product_id)
    if request.method == "POST":
        values = posted(request, catalog.PRODUCT_FIELDS)
        ok, _ = attempt(request, lambda: catalog.update_product(request.user, product.id, values), "Product saved.")
        if ok:
            return redirect("product-detail", product.id)
    else:
        values = {name: getattr(product, name) for name in catalog.PRODUCT_FIELDS}
    return render(request, "simple_form.html", {
        "title": f"Edit {product.name}", "fields": _product_fields(values),
        "back": "product-detail", "back_id": product.id,
    })


@page("catalog.manage")
def reference_lists(request):
    if request.method == "POST":
        kind = request.POST.get("kind", "")
        data = posted(request, ["name", "parent_id", "decimal_places", "percent"])
        return act(request, lambda: catalog.create_reference(request.user, kind, data), "Added.", "reference-lists")
    return render(request, "catalog/reference.html", {
        "categories": Category.objects.select_related("parent"), "brands": Brand.objects.all(),
        "units": Unit.objects.all(), "taxes": TaxRate.objects.all(),
    })


@page("suppliers.view")
def supplier_list(request):
    query = request.GET.get("q", "").replace("\x00", "")
    return render(request, "suppliers/list.html", {
        "page": paginate(request, Supplier.objects.filter(name__icontains=query)), "q": query,
        "query": query_string(request),
    })


def _supplier_fields(values):
    labels = [("name", "Name"), ("contact", "Contact person"), ("phone", "Phone"), ("email", "Email"),
              ("address", "Address"), ("tax_id", "Tax ID")]
    result = [field(name, label, value=values.get(name), required=name == "name") for name, label in labels]
    result.append(field("default_lead_time_days", "Default lead time (days)", "number",
                        values.get("default_lead_time_days")))
    result.append(field("is_active", "Active", "checkbox", values.get("is_active")))
    return result


@page("suppliers.manage")
def supplier_form(request, supplier_id=None):
    supplier = get_or_404(Supplier.objects, id=supplier_id) if supplier_id else Supplier()
    names = [*suppliers.TEXT_FIELDS, "default_lead_time_days", "is_active"]
    if request.method == "POST":
        values = posted(request, names)
        ok, saved = attempt(
            request, lambda: suppliers.save_supplier(request.user, values, supplier_id), "Supplier saved."
        )
        if ok:
            return redirect("supplier-detail", saved.id)
    else:
        values = {name: getattr(supplier, name) for name in names}
    return render(request, "simple_form.html", {
        "title": "Edit supplier" if supplier_id else "New supplier", "fields": _supplier_fields(values),
        "back": "supplier-list",
    })


@page("suppliers.view")
def supplier_detail(request, supplier_id):
    supplier = get_or_404(Supplier.objects, id=supplier_id)
    context = {
        "supplier": supplier,
        "links": SupplierProduct.objects.filter(supplier=supplier).select_related("product"),
        "receipts": supplier.receipts.all()[:20],
    }
    if request.user.can("po.view"):
        context["orders"] = procurement.orders(supplier_id=supplier.id)[:20]
        context["overdue"] = procurement.overdue_orders(supplier.id)
        context["metrics"] = procurement.supplier_metrics(supplier.id)
    return render(request, "suppliers/detail.html", context)

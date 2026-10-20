"""Every page renders for the roles that may see it, and refuses the others. Forms drive real services."""

import pytest
from django.urls import reverse

from apps.accounts import roles
from apps.inventory.models import GoodsReceipt
from apps.procurement import replenishment, services as orders
from apps.sales.models import Sale, SaleReturn
from apps.stocktake import services as stocktake
from tests.conftest import PASSWORD, days, key


@pytest.fixture
def data(shop):
    """One of everything, so that detail pages have something to show."""
    milk = shop.product(restock_returns=True, reorder_point="50")
    expiring = shop.stocked(milk, 5, expiry=2)
    batch = shop.stocked(milk, 20, expiry=40)
    sale = shop.sell(milk, 6)
    session = stocktake.start(shop.manager, "Weekly")
    run = replenishment.run(shop.manager, key())
    order = orders.create_order(
        shop.manager, supplier_id=shop.supplier.id, lines=[{"product_id": milk.id, "qty": "5", "unit_cost": ""}],
        note="", idempotency_key=key(),
    )
    return {
        "shop": shop, "product": milk, "batch": batch, "expiring": expiring, "sale": sale,
        "session": session, "run": run, "order": order,
        "receipt": GoodsReceipt.objects.first(),
    }


def pages(data):
    """(url, permission needed)."""
    shop = data["shop"]
    return [
        (reverse("dashboard"), None),
        (reverse("account"), None),
        (reverse("user-list"), "users.manage"),
        (reverse("user-edit", args=[shop.cashier.id]), "users.manage"),
        (reverse("settings"), "settings.manage"),
        (reverse("audit-log"), "audit.view"),
        (reverse("product-list"), "catalog.view"),
        (reverse("product-new"), "catalog.manage"),
        (reverse("product-detail", args=[data["product"].id]), "catalog.view"),
        (reverse("product-edit", args=[data["product"].id]), "catalog.manage"),
        (reverse("reference-lists"), "catalog.manage"),
        (reverse("supplier-list"), "suppliers.view"),
        (reverse("supplier-new"), "suppliers.manage"),
        (reverse("supplier-detail", args=[shop.supplier.id]), "suppliers.view"),
        (reverse("supplier-edit", args=[shop.supplier.id]), "suppliers.manage"),
        (reverse("stock-list"), "stock.view"),
        (reverse("batch-list"), "stock.view"),
        (reverse("batch-detail", args=[data["batch"].id]), "stock.view"),
        (reverse("receipt-list"), "stock.view"),
        (reverse("receive"), "receipt.override"),
        (reverse("receipt-detail", args=[data["receipt"].id]), "stock.view"),
        (reverse("expiring"), "stock.view"),
        (reverse("analytics"), "reports.view"),
        (reverse("expiry-alerts"), "stock.view"),
        (reverse("wastage-list"), "stock.view"),
        (reverse("pos"), "sales.sell"),
        (reverse("sale-list"), "sales.view"),
        (reverse("sale-detail", args=[data["sale"].id]), "sales.view"),
        (reverse("sale-receipt", args=[data["sale"].id]), "sales.view"),
        (reverse("sale-return", args=[data["sale"].id]), "sales.return"),
        (reverse("order-list"), "po.view"),
        (reverse("order-new"), "po.manage"),
        (reverse("order-detail", args=[data["order"].id]), "po.view"),
        (reverse("order-edit", args=[data["order"].id]), "po.manage"),
        (reverse("replenishment"), "po.manage"),
        (reverse("replenishment-detail", args=[data["run"].id]), "po.manage"),
        (reverse("stocktake-list"), "stocktake.count"),
        (reverse("stocktake-detail", args=[data["session"].id]), "stocktake.count"),
        (reverse("assistant"), "assistant.use"),
        (reverse("reports"), "reports.view"),
        *[(reverse("report", args=[name]), "reports.view") for name in
          ("sales", "velocity", "valuation", "wastage", "stockouts", "expiry", "purchases", "forecast")],
        (reverse("forecasting"), "forecast.view"),
    ]


@pytest.mark.parametrize("role", [roles.ADMIN, roles.MANAGER, roles.CASHIER, roles.STOCK])
def test_pages_follow_role_permissions(data, client, role):
    user = {
        roles.ADMIN: data["shop"].admin, roles.MANAGER: data["shop"].manager,
        roles.CASHIER: data["shop"].cashier, roles.STOCK: data["shop"].stock,
    }[role]
    client.force_login(user)
    for url, permission in pages(data):
        response = client.get(url)
        expected = 200 if permission is None or user.can(permission) else 403
        assert response.status_code == expected, (role, url)


def test_pages_require_sign_in(data, client):
    for url, _ in pages(data):
        response = client.get(url)
        assert response.status_code == 302 and response.url.startswith("/login/"), url


def test_inventory_staff_do_not_see_sales_figures(data, client):
    client.force_login(data["shop"].stock)
    response = client.get(reverse("dashboard"))
    assert response.context["data"]["sales"] is None
    assert response.context["data"]["stock_value"] is None
    assert b"Sales today" not in response.content


def test_no_inline_script_or_style(data, client):
    """The content security policy blocks them, so a page that used one would break silently."""
    client.force_login(data["shop"].admin)
    for url, _ in pages(data):
        html = client.get(url).content.decode()
        assert "<style" not in html and " style=" not in html, url
        assert " onclick=" not in html and " onsubmit=" not in html, url
        assert html.count("<script") == html.count("<script src="), url


def test_sign_in_and_out(shop, client):
    response = client.post(reverse("login"), {"username": "cashier", "password": "wrong"})
    assert b"Sign-in failed" in response.content
    response = client.post(reverse("login"), {"username": "cashier", "password": PASSWORD})
    assert response.status_code == 302
    assert client.get(reverse("pos")).status_code == 200
    client.post(reverse("logout"))
    assert client.get(reverse("pos")).status_code == 302


def test_receive_form_posts_stock_once(shop, client):
    milk = shop.product()
    client.force_login(shop.manager)
    form = {
        "key": "web-receipt-1", "kind": "DIRECT", "supplier_id": shop.supplier.id, "supplier_ref": "DN-1", "note": "",
        "line-po_line_id": [""], "line-product_id": [str(milk.id)], "line-qty": ["8"], "line-unit_cost": ["1.10"],
        "line-batch_number": ["LOT1"], "line-expiry_date": [str(days(20))], "line-mfg_date": [""],
    }
    first = client.post(reverse("receive"), form)
    second = client.post(reverse("receive"), form)
    assert first.status_code == second.status_code == 302
    assert first.url == second.url
    assert GoodsReceipt.objects.count() == 1


def test_receive_form_keeps_input_after_an_error(shop, client):
    milk = shop.product()
    client.force_login(shop.manager)
    response = client.post(reverse("receive"), {
        "key": "web-receipt-2", "kind": "DIRECT", "supplier_id": shop.supplier.id, "supplier_ref": "DN-2", "note": "",
        "line-po_line_id": [""], "line-product_id": [str(milk.id)], "line-qty": ["8"], "line-unit_cost": ["1.10"],
        "line-batch_number": ["LOT2"], "line-expiry_date": [str(days(-1))], "line-mfg_date": [""],
    })
    assert response.status_code == 200
    assert b"LOT2" in response.content and b'role="alert"' in response.content
    assert GoodsReceipt.objects.count() == 0


def test_return_form(data, client):
    shop, sale = data["shop"], data["sale"]
    line = sale.lines.get()
    client.force_login(shop.manager)
    response = client.post(reverse("sale-return", args=[sale.id]), {
        "key": "web-return-1", "reason": "unwanted", "refund_method": "CASH", "refund_reference": "",
        f"qty-{line.id}": "2", f"disposition-{line.id}": "QUARANTINE", f"allocation-{line.id}": "",
        f"note-{line.id}": "",
    })
    assert response.status_code == 302
    assert SaleReturn.objects.get().sale_id == sale.id


def test_cancel_sale_form(data, client):
    shop, sale = data["shop"], data["sale"]
    client.force_login(shop.cashier)
    client.post(reverse("sale-detail", args=[sale.id]), {"reason": "x"})
    assert Sale.objects.get(id=sale.id).status == Sale.COMPLETED  # cashiers cannot cancel
    client.force_login(shop.manager)
    client.post(reverse("sale-detail", args=[sale.id]), {"reason": "wrong item"})
    assert Sale.objects.get(id=sale.id).status == Sale.CANCELLED


def test_order_lifecycle_through_pages(data, client):
    shop, order = data["shop"], data["order"]
    url = reverse("order-detail", args=[order.id])
    client.force_login(shop.stock)
    client.post(url, {"what": "approve", "version": order.version})
    order.refresh_from_db()
    assert order.status == "DRAFT"
    client.force_login(shop.manager)
    client.post(url, {"what": "approve", "version": order.version})
    client.post(url, {"what": "submit", "expected_date": str(days(3))})
    client.post(url, {"what": "confirm", "expected_date": str(days(4))})
    order.refresh_from_db()
    assert order.status == "CONFIRMED"
    receive = client.get(reverse("order-receive", args=[order.id]))
    assert receive.status_code == 200 and order.supplier.name.encode() in receive.content


def test_stocktake_hides_expected_quantity_from_counters(data, client):
    url = reverse("stocktake-detail", args=[data["session"].id])
    client.force_login(data["shop"].stock)
    assert b"<th class=\"num\">Expected</th>" not in client.get(url).content
    client.force_login(data["shop"].manager)
    assert b"<th class=\"num\">Expected</th>" in client.get(url).content


def test_user_text_is_escaped(shop, client):
    shop.product(sku="EVIL", name="<script>alert(1)</script>")
    client.force_login(shop.manager)
    html = client.get(reverse("product-list")).content
    assert b"<script>alert(1)</script>" not in html and b"&lt;script&gt;" in html


def test_forms_need_a_csrf_token(shop):
    from django.test import Client

    strict = Client(enforce_csrf_checks=True)
    strict.force_login(shop.manager)
    response = strict.post(reverse("reference-lists"), {"kind": "brand", "name": "Acme"})
    assert response.status_code == 403

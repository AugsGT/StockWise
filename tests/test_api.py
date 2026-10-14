"""The JSON API: authentication, permissions, validation, idempotency and the checkout flow."""

import json

from django.test import Client

from apps.accounts import services as accounts
from apps.sales.models import Sale
from tests.conftest import key


def post(client, path, body, **headers):
    return client.post(f"/api/v1{path}", json.dumps(body), content_type="application/json", headers=headers)


def signed_in(user):
    client = Client()
    client.force_login(user)
    return client


def error_code(response):
    return response.json()["error"]["code"]


def test_requires_authentication(shop):
    response = Client().get("/api/v1/products")
    assert response.status_code == 401 and error_code(response) == "NOT_AUTHENTICATED"
    assert Client().get("/api/v1/products", headers={"Authorization": "Bearer nonsense"}).status_code == 401


def test_token_authentication_and_revocation(shop):
    token, secret = accounts.issue_token(shop.manager, "script")
    headers = {"Authorization": f"Bearer {secret}"}
    assert Client().get("/api/v1/me", headers=headers).json()["username"] == "manager"
    accounts.revoke_token(shop.manager, token.id)
    assert Client().get("/api/v1/me", headers=headers).status_code == 401


def test_session_posts_need_csrf(shop):
    client = Client(enforce_csrf_checks=True)
    client.force_login(shop.cashier)
    assert post(client, "/sales/quote", {"lines": []}).status_code == 403


def test_roles_are_enforced(shop):
    cashier = signed_in(shop.cashier)
    for path in ("/stock", "/suppliers", "/reports/sales", "/purchase-orders"):
        response = cashier.get(f"/api/v1{path}")
        assert response.status_code == 403 and error_code(response) == "PERMISSION_DENIED", path
    product = shop.product()
    visible = cashier.get(f"/api/v1/products/{product.id}").json()
    assert "default_cost" not in visible
    assert "default_cost" in signed_in(shop.manager).get(f"/api/v1/products/{product.id}").json()


def test_unknown_fields_are_rejected(shop):
    response = post(signed_in(shop.cashier), "/sales/quote", {"lines": [], "cashier_id": shop.admin.id})
    assert response.status_code == 400 and error_code(response) == "VALIDATION_ERROR"


def test_scan_quote_and_checkout(shop):
    milk = shop.product(price="2.20")
    shop.stocked(milk, 5)
    client = signed_in(shop.cashier)
    found = client.get("/api/v1/products/lookup", {"code": "milk"}).json()
    assert found["id"] == milk.id and float(found["available"]) == 5
    assert client.get("/api/v1/products/lookup", {"code": "nothing"}).status_code == 404

    quote = post(client, "/sales/quote", {"lines": [{"product_id": milk.id, "qty": "2", "discount": ""}]}).json()
    assert quote["grand_total"] == "4.40" and quote["discount_total"] == "0.00"
    assert Sale.objects.count() == 0

    body = {
        "lines": [{"product_id": milk.id, "qty": "2", "discount": "", "expected_price": "2.20"}],
        "payments": [{"method": "CASH", "amount": "10", "reference": ""}],
    }
    headers = {"Idempotency-Key": key("api")}
    first = post(client, "/sales", body, **headers)
    again = post(client, "/sales", body, **headers)
    assert first.status_code == 201 and again.status_code == 201
    assert first.json()["id"] == again.json()["id"] and first.json()["change"] == "5.60"
    assert Sale.objects.count() == 1

    changed = dict(body, payments=[{"method": "CASH", "amount": "20", "reference": ""}])
    response = post(client, "/sales", changed, **headers)
    assert response.status_code == 409 and error_code(response) == "IDEMPOTENCY_CONFLICT"


def test_checkout_failures_save_nothing(shop):
    milk = shop.product(price="2.20")
    shop.stocked(milk, 1)
    client = signed_in(shop.cashier)

    def checkout(line, headers=None):
        body = {"lines": [line], "payments": [{"method": "CASH", "amount": "100"}]}
        return post(client, "/sales", body, **(headers if headers is not None else {"Idempotency-Key": key("api")}))

    line = {"product_id": milk.id, "qty": "1"}
    assert checkout(line, headers={}).status_code == 400
    assert error_code(checkout(dict(line, qty="2"))) == "INSUFFICIENT_STOCK"
    assert error_code(checkout(dict(line, expected_price="1.00"))) == "PRICE_CHANGED"
    assert error_code(checkout(dict(line, discount="1.00"))) == "APPROVAL_REQUIRED"
    assert checkout(dict(line, qty="-1")).status_code == 400
    assert checkout(dict(line, qty="NaN")).status_code == 400
    assert checkout(dict(line, qty="0.5")).status_code == 400
    assert checkout(dict(line, product_id=999999)).status_code == 404
    assert Sale.objects.count() == 0


def test_read_endpoints_answer(shop):
    milk = shop.product()
    shop.stocked(milk, 5, expiry=3)
    shop.sell(milk, 1)
    client = signed_in(shop.manager)
    for path in (
        "/me", "/products", "/suppliers", "/stock", "/batches", "/receipts", "/wastage", "/sales",
        "/expiry/alerts", f"/expiry/risk?product_id={milk.id}", "/purchase-orders", "/stocktakes",
        "/reports/sales", f"/forecasts?product_id={milk.id}", "/model-runs",
    ):
        response = client.get(f"/api/v1{path}")
        assert response.status_code == 200, (path, response.content)


def test_api_documentation_needs_sign_in(shop):
    assert Client().get("/api/v1/docs").status_code == 302
    assert signed_in(shop.manager).get("/api/v1/docs").status_code == 200

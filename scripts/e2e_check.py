"""End-to-end check of a running installation, over HTTP and MCP.

It CREATES users, products, stock and sales. Run it only against an empty, disposable
database: it stops if any product already exists.

    E2E_URL=http://127.0.0.1:8000 E2E_ADMIN=<administrator> E2E_PASSWORD=<test password> \
        uv run python scripts/e2e_check.py

The same password is given to the three test users it creates. The MCP step starts
`manage.py run_mcp_server`, so the environment must also hold the application settings.
"""

import os
import re
import subprocess
import sys
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import anyio
import httpx2
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

URL = os.environ["E2E_URL"].rstrip("/")
ADMIN = os.environ["E2E_ADMIN"]
PASSWORD = os.environ["E2E_PASSWORD"]
PROJECT = Path(__file__).resolve().parent.parent
passed = 0


def check(condition, what):
    global passed
    if not condition:
        sys.exit(f"FAILED: {what}")
    passed += 1
    print(f"ok  {what}")


class User:
    """A browser-like session: cookies and the CSRF token."""

    def __init__(self, name):
        self.http = httpx2.Client(base_url=URL, timeout=30)
        self.http.get("/login/")
        response = self.form("/login/", username=name, password=PASSWORD)
        check(response.status_code == 302, f"{name} signs in")

    def form(self, path, **fields):
        fields["csrfmiddlewaretoken"] = self.http.cookies.get("csrftoken")
        return self.http.post(path, data=fields)

    def api(self, method, path, body=None, expect=200, key=None):
        headers = {"X-CSRFToken": self.http.cookies.get("csrftoken")}
        if method != "GET":
            headers["Idempotency-Key"] = key or uuid.uuid4().hex
        response = self.http.request(method, f"/api/v1{path}", json=body, headers=headers)
        if response.status_code != expect:
            sys.exit(f"FAILED: {method} {path} gave {response.status_code}: {response.text[:600]}")
        return response.json()


def option(html, text):
    found = re.search(rf'<option value="(\d+)"[^>]*>\s*{re.escape(text)}', html)
    check(found, f"{text} can be chosen")
    return int(found.group(1))


def main():
    anonymous = httpx2.Client(base_url=URL, timeout=30)
    response = anonymous.get("/login/")
    check(response.status_code == 200, "the sign-in page loads")
    check("default-src 'self'" in response.headers.get("content-security-policy", ""), "a content policy is sent")
    check(response.headers.get("x-frame-options") == "DENY", "framing is refused")
    check(anonymous.get("/static/app.css").status_code == 200, "static files are served")
    check(anonymous.get("/api/v1/products").status_code == 401, "the API needs sign-in")
    check(anonymous.get("/no-such-page/").text.count("Traceback") == 0, "errors show no traceback")

    admin = User(ADMIN)
    if admin.api("GET", "/products")["total_count"]:
        sys.exit("Stopped: this database already holds products. Use an empty, disposable database.")
    for fields in [
        {"kind": "category", "name": "Dairy"}, {"kind": "unit", "name": "each", "decimal_places": "0"},
        {"kind": "tax_rate", "name": "Standard", "percent": "10"},
    ]:
        check(admin.form("/reference/", **fields).status_code == 302, f"administrator adds a {fields['kind']}")
    for name, role in [("e2e-manager", "MANAGER"), ("e2e-cashier", "CASHIER"), ("e2e-stock", "STOCK")]:
        response = admin.form("/users/", username=name, role=role, password=PASSWORD)
        check(response.status_code == 302, f"administrator creates the {role.lower()} user")
    manager, cashier, stock = User("e2e-manager"), User("e2e-cashier"), User("e2e-stock")

    new_product = manager.http.get("/products/new/").text
    supplier = manager.api("POST", "/suppliers", {"name": "Fresh Co", "default_lead_time_days": 2}, 201)
    product = manager.api("POST", "/products", {
        "sku": "MILK", "name": "Fresh Milk", "category_id": option(new_product, "Dairy"),
        "unit_id": option(new_product, "each"), "tax_rate_id": option(new_product, "Standard"),
        "sell_price": "2.20", "default_cost": "1.00", "safety_stock": "30", "reorder_point": "10",
    }, 201)
    manager.api("POST", f"/products/{product['id']}/status", {"status": "ACTIVE"})
    manager.api("PUT", f"/suppliers/{supplier['id']}/products/{product['id']}",
                {"unit_cost": "1.00", "order_multiple": "12", "is_preferred": True})
    print("ok  catalogue and supplier are set up")

    run = manager.api("POST", "/replenishment/runs", expect=201)
    row = run["recommendations"][0]
    check(Decimal(row["suggested_qty"]) == 36, "reordering suggests a whole pack quantity")
    drafts = manager.api("POST", f"/replenishment/runs/{run['id']}/orders",
                         {"selections": [{"recommendation_id": row["id"], "qty": "36"}]})
    order = drafts["orders"][0]
    check(order["status"] == "DRAFT", "a draft order is made")
    cashier.api("POST", f"/purchase-orders/{order['id']}/approve", {"version": order["version"]}, 403)
    manager.api("POST", f"/purchase-orders/{order['id']}/approve", {"version": order["version"]})
    expected = str(date.today() + timedelta(days=2))
    order = manager.api("POST", f"/purchase-orders/{order['id']}/submit", {"expected_date": expected})
    check(order["status"] == "SUBMITTED", "the manager approves it and records it as sent")

    def delivery(reference, quantity, batch, shelf_life):
        return {
            "kind": "PO", "purchase_order_id": order["id"], "supplier_ref": reference,
            "lines": [{"po_line_id": order["lines"][0]["id"], "qty": quantity, "unit_cost": "1.00",
                       "batch_number": batch, "expiry_date": str(date.today() + timedelta(days=shelf_life))}],
        }

    first = stock.api("POST", "/receipts", delivery("DN-1", "12", "OLD", 5), 201, key="e2e-dn1")
    again = stock.api("POST", "/receipts", delivery("DN-1", "12", "OLD", 5), 201, key="e2e-dn1")
    check(first["id"] == again["id"], "a repeated delivery submission posts once")
    stock.api("POST", "/receipts", delivery("DN-2", "24", "NEW", 40), 201)
    check(manager.api("GET", f"/purchase-orders/{order['id']}")["status"] == "RECEIVED", "the order is received")

    cart = [{"product_id": product["id"], "qty": "14"}]
    quote = cashier.api("POST", "/sales/quote", {"lines": cart})
    check(Decimal(quote["grand_total"]) == Decimal("30.80"), "the till quotes the price")
    body = {"lines": cart, "payments": [{"method": "CASH", "amount": "40"}]}
    sale = cashier.api("POST", "/sales", body, 201, key="e2e-sale")
    repeat = cashier.api("POST", "/sales", body, 201, key="e2e-sale")
    check(sale["id"] == repeat["id"] and Decimal(sale["change"]) == Decimal("9.20"), "checkout sells once")
    allocations = sale["lines"][0]["allocations"]
    check([(a["batch_number"], Decimal(a["qty"])) for a in allocations] == [("OLD", 12), ("NEW", 2)],
          "the earliest expiry is sold first")
    receipt_page = cashier.http.get(f"/sales/{sale['id']}/receipt/")
    check(sale["receipt_number"] in receipt_page.text, "the receipt page shows the sale")
    cashier.api("POST", "/sales", {"lines": [{"product_id": product["id"], "qty": "999"}],
                                   "payments": [{"method": "CASH", "amount": "5000"}]}, 409)
    print("ok  overselling is refused")

    wrong = cashier.api("POST", "/sales", {"lines": [{"product_id": product["id"], "qty": "2"}],
                                           "payments": [{"method": "CASH", "amount": "5"}]}, 201)
    cashier.api("POST", f"/sales/{wrong['id']}/cancel", {"reason": "x"}, 403)
    cancelled = manager.api("POST", f"/sales/{wrong['id']}/cancel", {"reason": "Wrong items"})
    check(cancelled["status"] == "CANCELLED", "a manager cancels a sale")
    back = {"lines": [{"sale_line_id": sale["lines"][0]["id"], "qty": "1", "disposition": "DISPOSE"}],
            "reason": "Damaged", "refund_method": "CASH"}
    returned = manager.api("POST", f"/sales/{sale['id']}/returns", back, 201)
    check(Decimal(returned["refund_total"]) == Decimal("2.20"), "a return refunds the price paid")
    manager.api("POST", f"/receipts/{first['id']}/reverse", {"reason": "x"}, 409)
    print("ok  a used delivery cannot be reversed")

    batches = manager.api("GET", f"/batches?product_id={product['id']}")["items"]
    batch = next(b for b in batches if b["batch_number"] == "NEW")
    check(Decimal(batch["qty_remaining"]) == 22, "stock reflects delivery, sales and returns")
    stock.api("POST", "/wastage", {"batch_id": batch["id"], "qty": "1", "reason_code": "DAMAGED"}, 403)
    manager.api("POST", "/wastage", {"batch_id": batch["id"], "qty": "1", "reason_code": "DAMAGED"}, 201)
    print("ok  wastage above the limit needs a manager")

    session = manager.api("POST", "/stocktakes", {"name": "E2E count"}, 201)
    line = stock.api("GET", f"/stocktakes/{session['id']}")["lines"][0]
    stock.api("POST", f"/stocktakes/{session['id']}/counts", {"counts": [{"line_id": line["id"], "qty": "20"}]})
    stock.api("POST", f"/stocktakes/{session['id']}/submit")
    manager.api("POST", f"/stocktakes/{session['id']}/decisions",
                {"decisions": [{"line_id": line["id"], "decision": "ACCEPT", "reason": "Missing"}]})
    done = manager.api("POST", f"/stocktakes/{session['id']}/approve")
    check("APPROVED" in str(done), "the stocktake is counted, reviewed and approved")

    sales_report = manager.api("GET", "/reports/sales")
    check(sales_report, "the sales report answers")
    cashier.api("GET", "/reports/sales", expect=403)
    without_token = manager.http.post("/api/v1/stocktakes", json={"name": "x"})
    check(without_token.status_code == 403, "a session request without a CSRF token is refused")

    answer = manager.api("POST", "/assistant/messages", {"question": "Draft purchase orders"}, 201)
    check("Nothing has been created" in answer["content"], "the assistant only proposes")
    action = manager.api("GET", "/assistant/actions")["items"][0]
    drafted = manager.api("POST", f"/assistant/actions/{action['id']}/confirm")
    check(drafted["status"] == "DRAFT" and drafted["origin"] == "ASSISTANT", "confirming makes one draft")

    for user, paths in [
        (admin, ["/", "/users/", "/settings/", "/audit/", "/account/", "/reference/"]),
        (manager, ["/products/", "/suppliers/", "/stock/", "/batches/", "/receipts/", "/receipts/new/",
                   "/expiring/", "/expiry-alerts/", "/wastage/", "/sales/", "/orders/", "/orders/new/",
                   "/replenishment/", "/stocktakes/", "/reports/", "/reports/forecast/", "/forecasting/",
                   "/assistant/", "/api/v1/docs"]),
        (cashier, ["/", "/pos/"]),
    ]:
        broken = [path for path in paths if user.http.get(path).status_code != 200]
        check(not broken, f"pages load: {' '.join(paths)} {broken or ''}")

    page = manager.form("/account/", what="token", name="e2e-mcp").text
    token = re.search(r"st_[A-Za-z0-9_-]{20,}", page)
    check(token, "the manager creates an MCP token")
    anyio.run(mcp_check, token.group(), manager, supplier["id"], product["id"], drafted["id"])
    server_lifecycle(token.group())
    print(f"\n{passed} checks passed.")


def logged_calls():
    """How many MCP tool calls the application has logged."""
    code = "from apps.assistant.models import ToolCall; print(ToolCall.objects.filter(channel='mcp').count())"
    output = subprocess.run(
        [sys.executable, "manage.py", "shell", "--no-imports", "-c", code],
        cwd=str(PROJECT), capture_output=True, text=True, check=True,
    ).stdout
    return int(output.strip().splitlines()[-1])


def server_command(token):
    return {
        "command": sys.executable, "args": ["manage.py", "run_mcp_server"], "cwd": str(PROJECT),
        "env": {**os.environ, "STORE_MCP_TOKEN": token},
    }


async def mcp_check(token, manager, supplier_id, product_id, draft_id):
    before = logged_calls()
    calls = 0
    async with Client(stdio_client(StdioServerParameters(**server_command(token)))) as client:
        check(client.server_info.name == "store", "the MCP session initialises with the store server")
        tools = (await client.list_tools()).tools
        check(len(tools) == 20, "an MCP client lists the 20 tools over stdio")
        check(all(t.input_schema.get("additionalProperties") is False for t in tools),
              "every tool schema refuses unknown arguments")
        check(not any("user" in name for t in tools for name in t.input_schema.get("properties", {})),
              "no tool schema takes a user")

        async def call(name, arguments):
            nonlocal calls
            calls += 1
            return await client.call_tool(name, arguments)

        for name, arguments in [
            ("search_products", {"query": "Milk"}),
            ("search_suppliers", {}),
            ("get_inventory_status", {"product_ids": [product_id]}),
            ("get_supplier_products", {"supplier_id": supplier_id}),
            ("get_reorder_recommendations", {}),
            ("investigate_shortage", {"product_id": product_id}),
        ]:
            result = await call(name, arguments)
            check(not result.is_error, f"read-only tool {name} answers")
        for name, arguments, what in [
            ("search_products", {}, "a missing argument"),
            ("search_products", {"query": "Milk", "limit": "5"}, "a value of the wrong type"),
            ("search_products", {"query": "Milk", "user_id": 1}, "a user named in the arguments"),
        ]:
            result = await call(name, arguments)
            check(result.is_error and result.structured_content["code"] == "VALIDATION_ERROR", f"{what} is refused")
        refused = await call("approve_purchase_order", {})
        check(refused.is_error, "there is no tool that approves")

        proposal = await call("create_draft_purchase_order", {
            "supplier_id": supplier_id, "lines": [{"product_id": product_id, "quantity": "12"}],
        })
        check(not proposal.is_error and proposal.structured_content["status"] == "AWAITING_CONFIRMATION",
              "a proposal over MCP only waits for confirmation")
        action_id = proposal.structured_content["pending_action_id"]

        bearer = httpx2.Client(base_url=URL, timeout=30, headers={"Authorization": f"Bearer {token}"})
        check(bearer.get("/api/v1/products").status_code == 200, "the token may read through the API")
        response = bearer.post(f"/api/v1/assistant/actions/{action_id}/confirm")
        check(response.status_code in (401, 403), "the token cannot confirm a proposal")
        order = manager.api("GET", f"/purchase-orders/{draft_id}")
        response = bearer.post(f"/api/v1/purchase-orders/{draft_id}/approve", json={"version": order["version"]})
        check(response.status_code in (401, 403), "the token cannot approve an order")
        check(manager.api("GET", f"/purchase-orders/{draft_id}")["status"] == "DRAFT", "the order is still a draft")
        waiting = [a["id"] for a in manager.api("GET", "/assistant/actions")["items"]]
        check(action_id in waiting, "the proposal is still waiting")

        check(logged_calls() - before == calls, f"all {calls} MCP calls are logged")

        page = manager.http.get("/account/").text
        token_id = re.search(r'name="token_id" value="(\d+)"', page).group(1)
        manager.form("/account/", what="revoke", token_id=token_id)
        result = await client.call_tool("search_products", {"query": "Milk"})
        check(result.is_error and result.structured_content["code"] == "PERMISSION_DENIED",
              "a revoked token is refused in the running session")
        check((await client.list_tools()).tools == [], "a revoked token is offered no tools")


def server_lifecycle(revoked):
    """The server refuses a bad token, and ends when its input closes."""
    for token in ("", "st_not-a-token", revoked):
        command = server_command(token)
        done = subprocess.run(
            [command["command"], *command["args"]], cwd=command["cwd"], env=command["env"],
            input="", capture_output=True, text=True, timeout=60,
        )
        check(done.returncode != 0 and done.stdout == "", "the server does not start without a valid token")
    session = User(ADMIN)
    page = session.form("/account/", what="token", name="e2e-shutdown").text
    command = server_command(re.search(r"st_[A-Za-z0-9_-]{20,}", page).group())
    done = subprocess.run(
        [command["command"], *command["args"]], cwd=command["cwd"], env=command["env"],
        input="", capture_output=True, text=True, timeout=60,
    )
    check(done.returncode == 0, "the server exits cleanly when its input closes")


main()

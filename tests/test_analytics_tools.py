"""The analytics tools of the assistant: arguments, permissions, errors and MCP."""

import json

import pytest
from asgiref.sync import async_to_sync
from mcp import Client

from apps.accounts.models import User
from apps.accounts.roles import require
from apps.analytics import service
from apps.assistant import chat
from apps.assistant.mcp_server import build_server
from apps.assistant.models import ToolCall
from apps.assistant.runner import run_tool
from apps.assistant.tools import TOOLS
from apps.audit.models import AuditEvent
from apps.core.errors import PermissionDenied
from tests.analytics_helpers import TODAY, ago, on

NAMES = {
    "analyse_sales": "sales_report", "analyse_baskets": "basket_report",
    "get_inventory_value": "inventory_value_report",
    "analyse_inventory_performance": "inventory_performance_report",
    "analyse_procurement": "procurement_report",
}


@pytest.fixture
def store(shop):
    with on(ago(3)):
        shop.milk = shop.product("MILK")
        shop.stocked(shop.milk, 20)
    with on(TODAY, 9):
        shop.sell(shop.milk, 2)
    return shop


def call(user, name, arguments):
    return run_tool(user, name, arguments, "assistant")


@pytest.mark.parametrize("name", NAMES)
def test_a_tool_returns_exactly_what_the_service_calculates(store, name):
    with on(TODAY):
        result, failed = call(store.manager, name, {})
        direct = getattr(service, NAMES[name])(store.manager)
    assert not failed, result
    assert result == json.loads(json.dumps(direct))


def test_arguments_reach_the_service(store):
    with on(TODAY):
        result, failed = call(store.manager, "analyse_sales", {
            "period": "custom", "from_date": str(ago(3)), "to_date": str(TODAY), "group_by": "day",
            "product_ids": [store.milk.id], "include_trend": True,
        })
    assert not failed, result
    assert result["period"] == {"from": str(ago(3)), "to": str(TODAY), "name": "custom", "finished": False, "days": 4}
    assert [r["units"] for r in result["items"]] == ["2.000"]  # sales records start today
    assert result["quality"]["status"] == "partial"
    assert result["trend"]["verdict"] == "not_enough_history"


@pytest.mark.parametrize("name, arguments", [
    ("analyse_sales", {"period": "last_year"}),
    ("analyse_sales", {"group_by": "customer"}),
    ("analyse_sales", {"sql": "select 1"}),
    ("analyse_sales", {"limit": 101}),
    ("analyse_sales", {"limit": "5"}),
    ("analyse_sales", {"group_by": "product", "min_net_revenue": 5}),
    ("analyse_sales", {"group_by": "product", "min_net_revenue": "1e9"}),
    ("analyse_sales", {"from_date": "last week", "period": "custom"}),
    ("analyse_sales", {"category": "x\x00"}),
    ("analyse_sales", {"sort_by": "units"}),
    ("analyse_baskets", {"min_sales": 1}),
    ("get_inventory_value", {"on_date": "2999-01-01"}),
    ("analyse_inventory_performance", {"sort_by": "name"}),
    ("analyse_procurement", {"view": "paid"}),
    ("analyse_procurement", {"user_id": 1}),
])
def test_invalid_requests_are_refused_and_logged(store, name, arguments):
    with on(TODAY):
        result, failed = call(store.manager, name, arguments)
    assert failed and result["code"] == "VALIDATION_ERROR", result
    assert ToolCall.objects.get().error_code == "VALIDATION_ERROR"


@pytest.mark.parametrize("name", NAMES)
def test_every_permission_is_required(store, name, monkeypatch):
    permissions = TOOLS[name].permissions
    assert "reports.view" in permissions and len(permissions) > 1
    for missing in permissions:
        monkeypatch.setattr(User, "can", lambda self, permission: permission != missing)
        result, failed = call(store.manager, name, {})
        assert failed and result["code"] == "PERMISSION_DENIED", (name, missing)
        server = build_server(lambda: store.manager, "mcp")
        assert name not in {t.name for t in async_to_sync(_listed)(server)}


async def _listed(server):
    async with Client(server) as client:
        return (await client.list_tools()).tools


@pytest.mark.parametrize("who", ["cashier", "stock"])
def test_other_roles_cannot_use_them(store, who):
    for name in NAMES:
        result, failed = call(getattr(store, who), name, {})
        assert failed and result["code"] == "PERMISSION_DENIED"
        with pytest.raises(PermissionDenied):
            require(getattr(store, who), "reports.view")


def test_a_slow_analysis_is_reported_and_still_logged(store, monkeypatch):
    from django.db import connection

    def slow(*args):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(2)")

    monkeypatch.setattr(service, "TIMEOUT_MS", 100)
    monkeypatch.setattr(service.sales, "report", slow)
    result, failed = call(store.manager, "analyse_sales", {})
    assert failed and result["code"] == "QUERY_TOO_LARGE"
    assert ToolCall.objects.get().error_code == "QUERY_TOO_LARGE"
    assert AuditEvent.objects.filter(action="assistant.tool_called").count() == 1


def test_calls_change_nothing_but_the_log(store):
    from django.db import connection

    statements = []

    def record(execute, sql, params, many, context):
        statements.append(" ".join(sql.split()))
        return execute(sql, params, many, context)

    with on(TODAY), connection.execute_wrapper(record):
        for name in NAMES:
            call(store.manager, name, {})
    writes = [s for s in statements if s.split()[0] in ("INSERT", "UPDATE", "DELETE")]
    assert writes
    assert all(s.startswith(('INSERT INTO "assistant_tool_call"', 'INSERT INTO "audit_event"')) for s in writes), writes


@pytest.mark.parametrize("question", [
    "What was our revenue last month?", "Which products make the most profit?", "How much did we spend?",
    "What is bought together?", "What is our stock value?",
])
def test_keyword_mode_points_to_the_analytics_page(store, settings, question):
    settings.ASSISTANT_PROVIDER = "offline"
    reply = chat.ask(store.manager, question)
    assert "Business analytics page" in reply.content
    assert reply.tool_results == []


@pytest.mark.parametrize("tool, arguments", [
    ("analyse_sales", {"product_ids": [999999]}),
    ("analyse_baskets", {"product_id": 999999}),
    ("analyse_inventory_performance", {"product_ids": [999999]}),
    ("analyse_procurement", {"product_ids": [999999]}),
    ("analyse_procurement", {"supplier_id": 999999}),
])
def test_an_unknown_record_is_an_error_not_zero(shop, tool, arguments):
    result, failed = run_tool(shop.manager, tool, arguments, "assistant")
    assert failed and result["code"] == "NOT_FOUND", result

"""The database refuses broken data, whatever code writes it.

These tests bypass the services on purpose. They commit, so that the rules checked at
the end of a transaction run.
"""

import psycopg
import pytest
from django.db import IntegrityError, connection, transaction

from apps.core import clock
from apps.inventory.models import Batch, StockAdjustment
from apps.procurement import services as orders
from apps.sales import returns
from config import settings as runtime_settings
from tests.conftest import key


@pytest.fixture
def sold(live_shop):
    shop = live_shop
    milk = shop.product()
    batch = shop.stocked(milk, 10)
    sale = shop.sell(milk, 4)
    order = orders.create_order(
        shop.manager, supplier_id=shop.supplier.id, idempotency_key=key(),
        lines=[{"product_id": milk.id, "qty": "5", "unit_cost": ""}],
    )
    returns.create_return(
        shop.manager, sale.id, reason="x", refund_method="CASH", idempotency_key=key(),
        lines=[{"sale_line_id": sale.lines.get().id, "qty": "1", "disposition": "DISPOSE"}],
    )
    return {"shop": shop, "batch": batch, "sale": sale, "order": order}


def execute(sql, *params):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(sql, params)


@pytest.mark.parametrize("sql", [
    "UPDATE stock_movement SET quantity = quantity",
    "DELETE FROM stock_movement",
    "UPDATE audit_event SET reason = 'x'",
    "DELETE FROM audit_event",
    "UPDATE payment SET amount = 1",
    "DELETE FROM sale_line",
    "UPDATE sale_allocation SET qty = 1",
    "UPDATE wastage_record SET qty = 100",
    "DELETE FROM sale_return",
])
def test_history_cannot_be_changed_or_deleted(sold, sql):
    with pytest.raises(IntegrityError, match="append_only"):
        execute(sql)


@pytest.mark.parametrize("sql, rule", [
    ("UPDATE inventory_batch SET qty_remaining = qty_remaining + 1", "balance_equals_ledger"),
    ("UPDATE inventory_batch SET qty_remaining = -1", "inventory_batch|batch"),
    ("UPDATE inventory_batch SET unit_cost = 99", "batch_immutable"),
    ("UPDATE inventory_batch SET expiry_date = expiry_date + 30", "batch_immutable"),
    ("UPDATE sale SET grand_total = 0", "sale_immutable"),
    ("UPDATE sale SET status = 'CANCELLED', cancelled_at = now(), cancel_reason = 'x', "
     "cancelled_by_id = cashier_id", "cancel"),
    ("UPDATE po_line SET received_qty = 3", "po_received_equals_receipts"),
    ("UPDATE goods_receipt SET supplier_ref = 'OTHER'", "receipt_immutable"),
    ("UPDATE goods_receipt SET status = 'REVERSED', reversed_at = now(), reverse_reason = 'x', "
     "reversed_by_id = received_by_id", "reversal_is_complete"),
])
def test_balances_and_documents_cannot_be_falsified(sold, sql, rule):
    with pytest.raises(IntegrityError, match=rule):
        execute(sql)


def test_a_source_document_moves_stock_only_once(sold):
    with pytest.raises(IntegrityError):
        execute(
            "INSERT INTO stock_movement (batch_id, product_id, movement_type, quantity, balance_after, unit_cost,"
            " occurred_at, business_date, actor_id, allocation_id) "
            "SELECT batch_id, product_id, movement_type, quantity, 100, unit_cost, occurred_at, business_date,"
            " actor_id, allocation_id FROM stock_movement WHERE movement_type = 'SALE'"
        )


def test_stock_cannot_appear_without_a_movement(sold):
    batch = sold["batch"]
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Batch.objects.create(
                product_id=batch.product_id, batch_number="GHOST", received_at=clock.now(), unit_cost=1,
                qty_received=5, qty_remaining=5, expiry_date=batch.expiry_date,
            )


def test_a_document_without_its_stock_effect_is_refused(sold):
    shop = sold["shop"]
    with pytest.raises(IntegrityError, match="adjustment_has_movement"):
        with transaction.atomic():
            StockAdjustment.objects.create(
                batch=sold["batch"], qty=1, reason="x", recorded_by=shop.manager, business_date=clock.today(),
                created_at=clock.now(), idempotency_key="direct", request_hash="x" * 64,
            )


def test_returns_cannot_exceed_the_sale(sold):
    with pytest.raises(IntegrityError, match="return_exceeds_sold|append_only"):
        execute(
            "INSERT INTO sale_return_line (sale_return_id, allocation_id, qty, disposition, target_batch_id,"
            " refund_amount, condition_note) SELECT sale_return_id, allocation_id, 99, disposition,"
            " target_batch_id, 0, '' FROM sale_return_line"
        )


@pytest.mark.parametrize("sql", [
    "UPDATE stock_movement SET quantity = 1",
    "DELETE FROM audit_event",
    "UPDATE assistant_tool_call SET tool = 'x'",
    "DELETE FROM sale",
    "DELETE FROM inventory_batch",
    "TRUNCATE stock_movement",
    "ALTER TABLE stock_movement DISABLE TRIGGER ALL",
    "DROP TABLE audit_event",
    "CREATE TABLE probe (id int)",
    "UPDATE django_migrations SET name = 'x'",
    "SET session_replication_role = replica",
])
def test_the_running_application_role_is_restricted(sold, sql):
    """Connects to the test database with the credentials the web server uses."""
    runtime = runtime_settings.DATABASES["default"]
    with psycopg.connect(
        dbname=connection.settings_dict["NAME"], host=runtime["HOST"], port=runtime["PORT"],
        user=runtime["USER"], password=runtime["PASSWORD"], connect_timeout=5,
    ) as conn:
        assert conn.execute("SELECT count(*) FROM stock_movement").fetchone()[0] > 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql)
        conn.rollback()

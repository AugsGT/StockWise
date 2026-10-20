"""The read-only transaction guard, tried against the real PostgreSQL database."""

import pytest
from django.db import InternalError, connection, transaction

from apps.analytics import service
from apps.core.errors import ServiceError
from apps.core.models import Setting
from tests.analytics_helpers import TODAY, on


def current(name):
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting(%s)", [name])
        return cursor.fetchone()[0]


def settings_now():
    return current("transaction_read_only"), current("statement_timeout")


def write(user):
    Setting.objects.create(key="probe", value="x", updated_by=user)


# ---------------------------------------------------------------- on its own
@pytest.mark.django_db(transaction=True)
def test_on_its_own_it_reads_one_read_only_snapshot():
    assert not connection.in_atomic_block
    before = settings_now()
    with service.read_only():
        assert current("transaction_read_only") == "on"
        assert current("transaction_isolation") == "repeatable read"
        assert current("statement_timeout") == "5s"
    assert settings_now() == before == ("off", before[1])
    assert current("transaction_isolation") == "read committed"


def test_on_its_own_writes_are_rejected(live_shop):
    with pytest.raises(InternalError, match="read-only transaction"):
        with service.read_only():
            write(live_shop.admin)
    assert not Setting.objects.filter(key="probe").exists()
    write(live_shop.admin)  # the connection can write again afterwards
    assert Setting.objects.filter(key="probe").exists()


def test_a_snapshot_does_not_see_later_commits(live_shop):
    """Another connection commits while the analysis runs; the analysis does not see it."""
    other = connection.copy()
    try:
        with service.read_only():
            before = Setting.objects.count()
            with other.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO setting (key, value, updated_by_id, updated_at) VALUES ('later', '1', %s, now())",
                    [live_shop.admin.id],
                )
            assert Setting.objects.count() == before
        assert Setting.objects.count() == before + 1
    finally:
        other.close()


# ---------------------------------------------------------------- nested
@pytest.mark.django_db(transaction=True)
def test_nested_settings_end_with_the_inner_block():
    with transaction.atomic():
        before = settings_now()
        with service.read_only():
            assert settings_now() == ("on", "5s")
        assert settings_now() == before
        assert before[0] == "off"


def test_nested_the_outer_transaction_keeps_its_work_and_can_still_write(live_shop):
    with transaction.atomic():
        Setting.objects.create(key="before", value="1", updated_by=live_shop.admin)
        with service.read_only():
            assert Setting.objects.filter(key="before").exists()
        Setting.objects.create(key="after", value="1", updated_by=live_shop.admin)
    assert Setting.objects.filter(key__in=["before", "after"]).count() == 2


def test_nested_a_rejected_write_leaves_the_outer_transaction_usable(live_shop):
    with transaction.atomic():
        with pytest.raises(InternalError, match="read-only transaction"):
            with service.read_only():
                write(live_shop.admin)
        assert current("transaction_read_only") == "off"
        Setting.objects.create(key="after", value="1", updated_by=live_shop.admin)
    assert set(Setting.objects.filter(key__in=["probe", "after"]).values_list("key", flat=True)) == {"after"}


def test_nested_twice(live_shop):
    with service.read_only():
        with service.read_only():
            assert current("transaction_read_only") == "on"
        assert current("transaction_read_only") == "on"
        with pytest.raises(InternalError, match="read-only transaction"):
            with transaction.atomic():
                write(live_shop.admin)
    assert current("transaction_read_only") == "off"


# ---------------------------------------------------------------- neither can be undone from inside
@pytest.mark.parametrize("nested", [False, True])
def test_it_cannot_be_switched_back_to_read_write(live_shop, nested):
    def attempt():
        with service.read_only():
            current("transaction_read_only")  # a query has run
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ WRITE")

    with pytest.raises(InternalError, match="read-write mode"):
        if nested:
            with transaction.atomic():
                attempt()
        else:
            attempt()
    assert current("transaction_read_only") == "off"


@pytest.mark.parametrize("nested", [False, True])
def test_a_slow_query_is_stopped(live_shop, monkeypatch, nested):
    monkeypatch.setattr(service, "TIMEOUT_MS", 100)

    def slow():
        with service.read_only():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_sleep(2)")

    before = current("statement_timeout")
    if nested:
        with transaction.atomic():
            with pytest.raises(ServiceError) as error:
                slow()
            assert current("statement_timeout") == before
            write(live_shop.admin)
    else:
        with pytest.raises(ServiceError) as error:
            slow()
        assert current("statement_timeout") == before
    assert (error.value.code, error.value.status) == ("QUERY_TOO_LARGE", 503)


def test_other_errors_pass_through(live_shop):
    with pytest.raises(ZeroDivisionError):
        with service.read_only():
            1 / 0
    assert current("transaction_read_only") == "off"


# ---------------------------------------------------------------- the reports use it
REPORTS = [
    "sales_report", "basket_report", "inventory_value_report", "inventory_performance_report",
    "procurement_report",
]


@pytest.mark.parametrize("name", REPORTS)
def test_every_report_runs_read_only(live_shop, name):
    with on(TODAY):
        product = live_shop.product("MILK")
        live_shop.stocked(product, 5)
        live_shop.sell(product, 1)
        statements = []

        def record(execute, sql, params, many, context):
            statements.append(" ".join(sql.split()))
            return execute(sql, params, many, context)

        with connection.execute_wrapper(record):
            getattr(service, name)(live_shop.manager)
    guard = next(i for i, sql in enumerate(statements) if "REPEATABLE READ, READ ONLY" in sql)
    # Only the permission check may run before the guard, and nothing writes at all.
    assert all("user" in sql or "role" in sql or "auth" in sql for sql in statements[:guard])
    assert all(sql.startswith(("SELECT", "SET", "WITH")) for sql in statements)

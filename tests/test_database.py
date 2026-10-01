"""Checks the database connection and the two PostgreSQL roles.

The first test uses the temporary test database that pytest-django creates.
The others connect to the real application database, so db/setup_roles.sql must
have been run. They leave nothing behind.
"""

from contextlib import contextmanager

import psycopg
import pytest
from django.db import connection

from config import settings as runtime_settings
from config import settings_owner

RUNTIME = runtime_settings.DATABASES["default"]
OWNER = settings_owner.DATABASES["default"]


@contextmanager
def application_database(role):
    """Connects to the application database as `role` and always rolls back."""
    conn = psycopg.connect(
        dbname=RUNTIME["NAME"],
        host=RUNTIME["HOST"],
        port=RUNTIME["PORT"],
        user=role["USER"],
        password=role["PASSWORD"],
        connect_timeout=5,
    )
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def role_attributes(conn):
    return conn.execute(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls "
        "FROM pg_roles WHERE rolname = current_user"
    ).fetchone()


@pytest.mark.django_db
def test_django_connects_to_postgresql_17_as_the_owner():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_database(), current_user, "
            "current_setting('server_version_num')::int, "
            "current_setting('server_encoding')"
        )
        database, user, version, encoding = cursor.fetchone()

    assert database == f"test_{RUNTIME['NAME']}"
    assert user == OWNER["USER"]
    assert version // 10000 == 17
    assert encoding == "UTF8"


def test_application_and_owner_use_different_roles():
    assert RUNTIME["USER"] != OWNER["USER"]


def test_owner_role_can_create_test_databases_but_is_not_a_superuser():
    with application_database(OWNER) as conn:
        superuser, createdb, createrole, bypass_rls = role_attributes(conn)

    assert createdb
    assert not superuser
    assert not createrole
    assert not bypass_rls


def test_runtime_role_has_no_administrative_rights():
    with application_database(RUNTIME) as conn:
        attributes = role_attributes(conn)
        is_owner_member, can_create_schema, can_use_public, can_create_table = conn.execute(
            "SELECT pg_has_role(current_user, %s, 'MEMBER'), "
            "has_database_privilege(current_database(), 'CREATE'), "
            "has_schema_privilege('public', 'USAGE'), "
            "has_schema_privilege('public', 'CREATE')",
            [OWNER["USER"]],
        ).fetchone()

    assert attributes == (False, False, False, False)
    assert not is_owner_member
    assert not can_create_schema
    assert can_use_public
    assert not can_create_table


def test_runtime_role_cannot_create_a_table():
    with application_database(RUNTIME) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE TABLE runtime_probe (id int)")


def test_new_owner_tables_give_the_runtime_role_limited_access():
    with application_database(OWNER) as conn:
        # Rolled back on exit, so the table is never saved.
        conn.execute("CREATE TABLE privilege_probe (id bigint GENERATED ALWAYS AS IDENTITY)")
        granted = {
            privilege: conn.execute(
                "SELECT has_table_privilege(%s, 'public.privilege_probe', %s)",
                [RUNTIME["USER"], privilege],
            ).fetchone()[0]
            for privilege in ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"]
        }

    assert granted == {
        "SELECT": True,
        "INSERT": True,
        "UPDATE": True,
        "DELETE": False,
        "TRUNCATE": False,
    }

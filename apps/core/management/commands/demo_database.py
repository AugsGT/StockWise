"""Creates, migrates or resets the demonstration database. Needs the owner role.

    $env:DB_NAME = 'store_demo'
    python manage.py demo_database --settings=config.settings_owner
"""

import psycopg
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from psycopg import sql

SUFFIX = "_demo"


def _connect(database):
    options = connection.settings_dict
    return psycopg.connect(
        dbname=database, host=options["HOST"], port=options["PORT"], user=options["USER"],
        password=options["PASSWORD"], autocommit=True, connect_timeout=5,
    )


def refuse_foreign_records(name):
    """A reset is allowed only if the database is empty or holds a generated history."""
    with _connect(name) as db:
        if db.execute("SELECT to_regclass('public.setting')").fetchone()[0] is None:
            if db.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'").fetchone()[0]:
                raise CommandError(f"'{name}' holds tables this project did not create. Nothing was changed.")
            return
        if db.execute("SELECT 1 FROM setting WHERE key = 'synthetic_run'").fetchone():
            return
        for table in ("product", "supplier", "sale", "purchase_order"):
            if db.execute("SELECT to_regclass(%s)", [f"public.{table}"]).fetchone()[0] is None:
                continue
            if db.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(table))).fetchone():
                raise CommandError(
                    f"'{name}' holds records the generator did not create. Nothing was changed."
                )


class Command(BaseCommand):
    help = "Create (or with --reset, empty) the database for synthetic data. Name must end in _demo."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete everything in the demonstration database.")

    def handle(self, *args, **options):
        name = connection.settings_dict["NAME"]
        if not name.endswith(SUFFIX):
            raise CommandError(f"The database is '{name}'. Set DB_NAME to a name ending in {SUFFIX}.")
        connection.close()
        runtime = sql.Identifier(settings.RUNTIME_DB_ROLE)
        database = sql.Identifier(name)
        try:
            with _connect("postgres") as server:
                exists = server.execute("SELECT 1 FROM pg_database WHERE datname = %s", [name]).fetchone()
                if exists and options["reset"]:
                    refuse_foreign_records(name)
                    server.execute(sql.SQL("DROP DATABASE {}").format(database))
                    self.stdout.write(f"Dropped {name}.")
                    exists = False
                if not exists:
                    server.execute(sql.SQL("CREATE DATABASE {} ENCODING 'UTF8' TEMPLATE template0").format(database))
                    server.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(database))
                    server.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, runtime))
                    self.stdout.write(f"Created {name}.")
            if not exists:
                with _connect(name) as db:
                    db.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
                    db.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(runtime))
        except psycopg.errors.ObjectInUse:
            raise CommandError(f"'{name}' is in use. Stop the application connected to it and try again.")
        except psycopg.errors.InsufficientPrivilege:
            raise CommandError("This needs the owner role: add --settings=config.settings_owner.")
        call_command("migrate", verbosity=0)
        self.stdout.write(f"{name} is ready.")

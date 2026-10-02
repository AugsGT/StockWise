"""Grants the runtime database role exactly the access it needs.

Applied after every migrate, so the application and test databases match. Everything
is revoked first, so removing a table from a list below removes the privilege.
"""

from django.conf import settings
from django.db import connections

# Rows may be added but never changed or removed.
APPEND_ONLY = {
    "audit_event", "stock_movement", "goods_receipt_line", "wastage_record", "stock_adjustment",
    "sale_line", "sale_allocation", "sale_return", "sale_return_line", "payment",
    "assistant_tool_call", "assistant_run",
}
# Tables where the application needs to delete rows.
DELETABLE = {
    "django_session", "user_groups", "user_user_permissions", "auth_group", "auth_group_permissions",
    "product_barcode", "supplier_product", "po_line", "daily_product_stat", "forecast",
}
# Written only by the owner role during migration.
READ_ONLY = {"django_migrations", "django_content_type", "auth_permission"}


def grant_after_migrate(sender, using, **kwargs):
    apply_grants(using)


def apply_grants(using="default"):
    role = settings.RUNTIME_DB_ROLE
    connection = connections[using]
    quote = connection.ops.quote_name
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s AND rolname <> current_user", [role])
        if cursor.fetchone() is None:
            return
        cursor.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tableowner = current_user"
        )
        tables = sorted(row[0] for row in cursor.fetchall())
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {quote(role)}")
        cursor.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {quote(role)}")
        for table in tables:
            if table in READ_ONLY:
                privileges = "SELECT"
            elif table in APPEND_ONLY:
                privileges = "SELECT, INSERT"
            elif table in DELETABLE:
                privileges = "SELECT, INSERT, UPDATE, DELETE"
            else:
                privileges = "SELECT, INSERT, UPDATE"
            cursor.execute(f"REVOKE ALL ON {quote(table)} FROM {quote(role)}")
            cursor.execute(f"GRANT {privileges} ON {quote(table)} TO {quote(role)}")

"""Document numbers from database sequences: unique and increasing, gaps allowed."""

from django.db import connection

SEQUENCES = {"GR": "seq_receipt", "S": "seq_sale", "R": "seq_return", "PO": "seq_purchase_order"}


def next_number(prefix):
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval(%s)", [SEQUENCES[prefix]])
        return f"{prefix}-{cursor.fetchone()[0]:06d}"

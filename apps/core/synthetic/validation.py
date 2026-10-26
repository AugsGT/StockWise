"""Checks a generated database with its own queries, not the code that wrote it.

`integrity` checks hold for any history. `scenario_checks` confirm that each injected
situation can actually be seen in the records.
"""

import hashlib
from datetime import timedelta

from django.db import connection

# Each query returns the rows that break the rule; no rows means the rule holds.
INTEGRITY = {
    "sale totals equal their lines": """
        SELECT s.id FROM sale s JOIN sale_line l ON l.sale_id = s.id
        GROUP BY s.id
        HAVING s.grand_total <> sum(l.line_total) OR s.discount_total <> sum(l.discount)
            OR s.tax_total <> sum(l.tax_amount)""",
    "payments equal the sale total": """
        SELECT s.id FROM sale s
        LEFT JOIN payment p ON p.sale_id = s.id AND p.direction = 'IN'
        GROUP BY s.id HAVING s.grand_total <> coalesce(sum(p.amount), 0)""",
    "refunds equal their returns": """
        SELECT r.id FROM sale_return r
        JOIN sale_return_line l ON l.sale_return_id = r.id
        GROUP BY r.id
        HAVING r.refund_total <> sum(l.refund_amount)
            OR r.refund_total <> coalesce(
                (SELECT sum(p.amount) FROM payment p WHERE p.sale_return_id = r.id), 0)""",
    "returns do not exceed sales": """
        SELECT a.id FROM sale_allocation a JOIN sale_return_line l ON l.allocation_id = a.id
        GROUP BY a.id HAVING sum(l.qty) > a.qty""",
    "batch balances equal the movement ledger": """
        SELECT b.id FROM inventory_batch b LEFT JOIN stock_movement m ON m.batch_id = b.id
        GROUP BY b.id HAVING b.qty_remaining <> coalesce(sum(m.quantity), 0) OR b.qty_remaining < 0""",
    "no expired batch was sold": """
        SELECT a.id FROM sale_allocation a
        JOIN sale_line l ON l.id = a.sale_line_id JOIN sale s ON s.id = l.sale_id
        JOIN inventory_batch b ON b.id = a.batch_id
        WHERE b.expiry_date < s.business_date""",
    "order received quantities equal their receipts": """
        SELECT l.id FROM po_line l
        LEFT JOIN goods_receipt_line r ON r.po_line_id = l.id
        GROUP BY l.id HAVING l.received_qty <> coalesce(sum(r.qty), 0)""",
    "sale lines have allocations for their whole quantity": """
        SELECT l.id FROM sale_line l LEFT JOIN sale_allocation a ON a.sale_line_id = l.id
        GROUP BY l.id HAVING l.qty <> coalesce(sum(a.qty), 0)""",
}

COUNTS = [
    "product", "supplier", "sale", "sale_line", "sale_return", "payment", "purchase_order", "po_line",
    "goods_receipt", "inventory_batch", "stock_movement", "wastage_record", "stocktake_session",
    "daily_product_stat",
]


def _rows(sql, parameters=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, parameters)
        return cursor.fetchall()


def _table_names():
    # Some models keep Django's default name, app_model.
    existing = [row[0] for row in _rows("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
    names = {}
    for wanted in COUNTS:
        matches = [t for t in existing if t == wanted] or [t for t in existing if t.endswith(f"_{wanted}")]
        if matches:
            names[wanted] = matches[0]
    return names


def counts():
    return {
        wanted: _rows(f'SELECT count(*) FROM "{table}"')[0][0] for wanted, table in _table_names().items()
    }


def _sold_out_of_order():
    """Replays the ledger: no sale may take a batch while an earlier-expiry one had stock.

    Quarantined batches are left out: the generator never releases or holds a batch
    that has already been on sale.
    """
    batches = {
        row[0]: (row[1], (row[2] is None, row[2], row[3], row[0]), row[2], row[4])
        for row in _rows("SELECT id, product_id, expiry_date, received_at, hold_status FROM inventory_batch")
    }
    stock = {}  # product: {batch: quantity}
    wrong = []
    for movement_id, batch_id, kind, quantity, day in _rows(
        "SELECT id, batch_id, movement_type, quantity, business_date FROM stock_movement ORDER BY id"
    ):
        product, order, expiry, _ = batches[batch_id]
        held = stock.setdefault(product, {})
        if kind == "SALE":
            for other, left in held.items():
                _, other_order, other_expiry, status = batches[other]
                if (
                    left > 0 and status == "AVAILABLE" and other_order < order
                    and (other_expiry is None or other_expiry >= day)
                ):
                    wrong.append(movement_id)
                    break
        held[batch_id] = held.get(batch_id, 0) + quantity
        if held[batch_id] == 0:
            del held[batch_id]
    return wrong


def integrity():
    """[{check, passed, failures}]"""
    results = []
    for name, sql in INTEGRITY.items():
        rows = _rows(sql)
        results.append({"check": name, "passed": not rows, "failures": len(rows)})
    wrong = _sold_out_of_order()
    results.append({"check": "stock was sold first expired, first out", "passed": not wrong, "failures": len(wrong)})
    return results


def _units(sku_list, start, end):
    return float(_rows(
        """SELECT coalesce(sum(l.qty), 0) FROM sale_line l
           JOIN sale s ON s.id = l.sale_id JOIN product p ON p.id = l.product_id
           WHERE s.status = 'COMPLETED' AND p.sku = ANY(%s) AND s.business_date BETWEEN %s AND %s""",
        [sku_list, start, end],
    )[0][0])


def _evidence(entry, config):
    """(passed, text) for one scenario of the ground truth."""
    skus = [p["sku"] for p in entry["products"]]
    start, end = entry["from"], entry["to"]
    kind = entry["type"]
    if kind == "supplier_disruption":
        late, total = _rows(
            """SELECT count(*) FILTER (WHERE coalesce(
                          (SELECT min(r.business_date) FROM goods_receipt r WHERE r.purchase_order_id = o.id),
                          %s) > o.expected_date),
                      count(*)
               FROM purchase_order o WHERE o.number = ANY(%s) AND o.status <> 'CANCELLED'""",
            [config.end_date, entry["orders"]],
        )[0]
        return late > 0, f"{late} of {total} orders placed during the disruption were late"
    if kind == "demand_spike":
        days = (config.end_date - _date(start)).days + 1
        before = _units(skus, _date(start) - timedelta(days=days), _date(start) - timedelta(days=1))
        during = _units(skus, start, end)
        return during > before * 1.4, f"units {before:.0f} before, {during:.0f} during"
    if kind == "expiry_exposure":
        left = float(_rows(
            """SELECT coalesce(sum(b.qty_remaining), 0) FROM inventory_batch b JOIN product p ON p.id = b.product_id
               WHERE p.sku = ANY(%s) AND b.expiry_date BETWEEN %s AND %s""",
            [skus, config.end_date + timedelta(days=1), config.end_date + timedelta(days=7)],
        )[0][0])
        return left > 20, f"{left:.0f} units expire within 7 days after the history ends"
    if kind == "slow_moving":
        sold = _units(skus, start, end)
        held = float(_rows(
            """SELECT coalesce(sum(b.qty_remaining), 0) FROM inventory_batch b JOIN product p ON p.id = b.product_id
               WHERE p.sku = ANY(%s)""", [skus],
        )[0][0])
        return held > sold, f"{sold:.0f} units sold, {held:.0f} still held"
    if kind == "stock_out":
        out = _rows(
            """SELECT count(*) FROM daily_product_stat d JOIN product p ON p.id = d.product_id
               WHERE p.sku = ANY(%s) AND d.was_out_of_stock AND d.date BETWEEN %s AND %s""",
            [skus, start, end],
        )[0][0]
        return out > 0, f"{out} product-days out of stock"
    if kind == "cost_increase":
        row = _rows(
            """SELECT avg(l.unit_cost / p.default_cost) FILTER (WHERE r.business_date < %s),
                      avg(l.unit_cost / p.default_cost) FILTER (WHERE r.business_date > %s)
               FROM goods_receipt_line l JOIN goods_receipt r ON r.id = l.receipt_id
               JOIN product p ON p.id = l.product_id
               WHERE p.sku = ANY(%s) AND r.kind = 'PO'""",
            [start, _date(start) + timedelta(days=7), skus],
        )[0]
        passed = None not in row and float(row[1]) > float(row[0]) * 1.08
        return passed, f"received cost against original: {row[0]} before, {row[1]} after"
    if kind == "inventory_discrepancy":
        total = _rows(
            """SELECT coalesce(sum(m.quantity), 0) FROM stock_movement m
               JOIN inventory_batch b ON b.id = m.batch_id JOIN product p ON p.id = b.product_id
               WHERE m.stocktake_line_id IS NOT NULL AND p.sku = ANY(%s)""", [skus],
        )[0][0]
        return total < 0, f"stocktake adjustments total {total}"
    if kind == "promotion":
        discounted = _rows(
            """SELECT count(*) FROM sale_line l JOIN sale s ON s.id = l.sale_id JOIN product p ON p.id = l.product_id
               WHERE l.discount > 0 AND p.sku = ANY(%s) AND s.business_date BETWEEN %s AND %s""",
            [skus, start, end],
        )[0][0]
        together = _rows(
            """SELECT count(*) FROM (
                   SELECT l.sale_id FROM sale_line l JOIN product p ON p.id = l.product_id
                   WHERE p.sku = ANY(%s) GROUP BY l.sale_id) one
               JOIN (SELECT l.sale_id FROM sale_line l JOIN product p ON p.id = l.product_id
                   WHERE p.sku = ANY(%s) GROUP BY l.sale_id) two USING (sale_id)""",
            [skus[:1], skus[1:2]],
        )[0][0]
        return discounted > 0 and together > 0, f"{discounted} discounted lines, {together} sales with the pair"
    raise ValueError(kind)


def _date(text):
    from datetime import date

    return date.fromisoformat(text) if isinstance(text, str) else text


def scenario_checks(truth, config):
    results = []
    for entry in truth["scenarios"]:
        passed, text = _evidence(entry, config)
        results.append({"check": entry["type"], "passed": bool(passed), "evidence": text})
    return results


def fingerprint():
    """A digest of the business content, without database ids or document numbers."""
    digest = hashlib.sha256()
    for sql in (
        """SELECT s.sold_at, s.status, s.grand_total, p.sku, l.qty, l.discount
           FROM sale s JOIN sale_line l ON l.sale_id = s.id JOIN product p ON p.id = l.product_id
           ORDER BY s.sold_at, s.id, l.line_no""",
        """SELECT m.occurred_at, m.movement_type, m.quantity, p.sku, b.unit_cost, b.expiry_date
           FROM stock_movement m JOIN inventory_batch b ON b.id = m.batch_id
           JOIN product p ON p.id = b.product_id ORDER BY m.id""",
        """SELECT o.created_at, o.status, p.sku, l.ordered_qty, l.unit_cost
           FROM po_line l JOIN purchase_order o ON o.id = l.purchase_order_id
           JOIN product p ON p.id = l.product_id ORDER BY o.id, p.sku""",
    ):
        for row in _rows(sql):
            digest.update(repr(tuple(str(value) for value in row)).encode())
    return digest.hexdigest()

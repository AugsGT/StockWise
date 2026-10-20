"""Products bought together and the size of sales. No customer is identified."""

from decimal import Decimal

from django.db import connection

from apps.analytics import calculations as calc
from apps.analytics import periods, sales
from apps.catalog.models import Product

MAX_DAYS = 366
MIN_SALES = 5
PAIR_LIMIT = 101

PAIRS = """
WITH items AS (
    SELECT DISTINCT l.sale_id, l.product_id
      FROM sale_line l JOIN sale s ON s.id = l.sale_id
     WHERE s.status = 'COMPLETED' AND s.business_date BETWEEN %(start)s AND %(end)s
), per_product AS (
    SELECT product_id, count(*) AS sales FROM items GROUP BY product_id
)
SELECT a.product_id, b.product_id, count(*) AS together, pa.sales, pb.sales, count(*) OVER () AS pairs
  FROM items a
  JOIN items b ON b.sale_id = a.sale_id AND b.product_id > a.product_id
  JOIN per_product pa ON pa.product_id = a.product_id
  JOIN per_product pb ON pb.product_id = b.product_id
 WHERE %(product)s::bigint IS NULL OR a.product_id = %(product)s OR b.product_id = %(product)s
 GROUP BY a.product_id, b.product_id, pa.sales, pb.sales
HAVING count(*) >= %(minimum)s
 ORDER BY together DESC, a.product_id, b.product_id
 LIMIT %(limit)s
"""

SIZES = """
WITH baskets AS (
    SELECT s.id, s.grand_total AS value, count(l.id) AS lines
      FROM sale s JOIN sale_line l ON l.sale_id = s.id
     WHERE s.status = 'COMPLETED' AND s.business_date BETWEEN %(start)s AND %(end)s
     GROUP BY s.id
), middle AS (
    SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY value)::numeric AS value FROM baskets
)
SELECT count(*),
       min(b.value), max(b.value), avg(b.value), max(m.value),
       percentile_cont(0.9) WITHIN GROUP (ORDER BY b.value)::numeric,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY b.lines)::numeric,
       percentile_cont(0.9) WITHIN GROUP (ORDER BY b.lines)::numeric,
       count(*) FILTER (WHERE b.lines = 1),
       count(*) FILTER (WHERE b.lines BETWEEN 2 AND 3),
       count(*) FILTER (WHERE b.lines BETWEEN 4 AND 5),
       count(*) FILTER (WHERE b.lines BETWEEN 6 AND 10),
       count(*) FILTER (WHERE b.lines > 10),
       count(*) FILTER (WHERE b.value <= m.value / 2),
       count(*) FILTER (WHERE b.value > m.value / 2 AND b.value <= m.value),
       count(*) FILTER (WHERE b.value > m.value AND b.value <= m.value * 2),
       count(*) FILTER (WHERE b.value > m.value * 2)
  FROM baskets b CROSS JOIN middle m
"""

LINE_BANDS = ["1 line", "2 to 3 lines", "4 to 5 lines", "6 to 10 lines", "11 lines or more"]
VALUE_BANDS = [
    "up to half the median value", "half the median to the median",
    "the median to twice the median", "more than twice the median",
]


def report(period, product_id=None, min_sales=MIN_SALES):
    first = sales.first_sale_date()
    coverage = periods.coverage(period, first)
    values = {
        "start": period.start, "end": period.end, "product": product_id, "minimum": min_sales,
        "limit": PAIR_LIMIT,
    }
    with connection.cursor() as cursor:
        cursor.execute(SIZES, values)
        sizes = cursor.fetchone()
        cursor.execute(PAIRS, values)
        found = cursor.fetchall()
    count = sizes[0]
    totals = {
        "transactions": count, "smallest_value": sizes[1], "largest_value": sizes[2],
        "avg_transaction_value": sizes[3], "median_value": sizes[4], "p90_value": sizes[5],
        "median_lines": sizes[6], "p90_lines": sizes[7],
    }
    if coverage == periods.NOT_RECORDED:
        totals = dict.fromkeys(totals)
    distribution = []
    if count:
        for kind, names, counts in (("Lines", LINE_BANDS, sizes[8:13]), ("Value", VALUE_BANDS, sizes[13:17])):
            distribution += [
                {"measure": kind, "band": name, "transactions": number, "share_pct": calc.share(Decimal(number), Decimal(count))}
                for name, number in zip(names, counts)
            ]

    products = Product.objects.in_bulk({row[0] for row in found} | {row[1] for row in found})
    items = []
    for first_id, second_id, together, first_sales, second_sales, _ in found:
        if second_id == product_id:  # the chosen product is always the first column
            first_id, second_id, first_sales, second_sales = second_id, first_id, second_sales, first_sales
        items.append({
            "product_id": first_id, "name": products[first_id].name,
            "other_product_id": second_id, "other_name": products[second_id].name,
            "sales_together": together,
            "share_of_first_pct": calc.share(Decimal(together), Decimal(first_sales)),
            "share_of_other_pct": calc.share(Decimal(together), Decimal(second_sales)),
            "lift": calc.ratio(Decimal(together) * count, Decimal(first_sales) * second_sales),
        })
    notes = [
        f"Pairs found in fewer than {min_sales} sales are hidden. Selling together does not show that "
        "one product causes the other to sell."
    ]
    if found and found[0][5] > len(items):
        notes.append(f"{found[0][5]} pairs qualify; only the most frequent are listed.")
    return {
        "coverage": coverage, "first_recorded": first, "totals": {k: {"value": v} for k, v in totals.items()},
        "items": items, "total_count": found[0][5] if found else 0, "distribution": distribution,
        "notes": notes, "estimates": [],
    }

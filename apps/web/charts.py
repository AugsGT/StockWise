"""Positions for the two charts, drawn as SVG by templates/analytics/chart.html.

One series, so one colour and no legend, except that an earlier period is drawn as an
outline. Every figure is also in the table under the chart.
"""

from decimal import Decimal

WIDTH = 720
LABEL_WIDTH = 180
VALUE_WIDTH = 90
BAR_ROW = 30
LINE_HEIGHT = 220
MARGIN_LEFT = 90
MAX_BARS = 15


def _shorten(text, length=26):
    return text if len(text) <= length else f"{text[:length - 1]}…"


def bars(title, rows):
    """Horizontal bars for a ranking. A row is (label, value, text, earlier, earlier text);
    value and earlier are decimal text or None."""
    rows = [row for row in rows if row[1] is not None][:MAX_BARS]
    if not rows:
        return None
    numbers = [float(row[1]) for row in rows] + [float(row[3]) for row in rows if row[3] is not None]
    low, high = min(0.0, *numbers), max(0.0, *numbers)
    space = WIDTH - LABEL_WIDTH - 2 * VALUE_WIDTH
    scale = space / ((high - low) or 1)
    zero = LABEL_WIDTH + VALUE_WIDTH - low * scale
    compared = any(row[3] is not None for row in rows)
    row_height = BAR_ROW + 8 if compared else BAR_ROW
    marks = []
    for index, (label, value, text, earlier, earlier_text) in enumerate(rows):
        top = index * row_height + 4
        number = float(value)
        length = abs(number) * scale
        mark = {
            "label": _shorten(label), "tip": f"{label}: {text}", "text": text,
            "x": round(zero if number >= 0 else zero - length, 1), "width": round(length, 1),
            "y": top, "middle": top + 12,
            "text_x": round(zero + length + 6 if number >= 0 else zero - length - 6, 1),
            "anchor": "start" if number >= 0 else "end",
        }
        if earlier is not None:
            before = float(earlier)
            size = abs(before) * scale
            mark["earlier"] = {
                "x": round(zero if before >= 0 else zero - size, 1), "width": round(size, 1), "y": top + 19,
                "tip": f"{label}, earlier: {earlier_text}",
            }
        marks.append(mark)
    return {
        "kind": "bars", "title": title, "width": WIDTH, "height": len(rows) * row_height + 8, "marks": marks,
        "zero": round(zero, 1), "label_x": LABEL_WIDTH - 8, "compared": compared,
    }


def line(title, rows):
    """A line over time. A row is (label, value, text); rows without a value are left out."""
    rows = [row for row in rows if row[1] is not None]
    if len(rows) < 2:
        return None
    numbers = [Decimal(row[1]) for row in rows]
    low, high = min(Decimal(0), *numbers), max(Decimal(0), *numbers)
    height = LINE_HEIGHT - 50
    scale = height / float((high - low) or 1)
    step = (WIDTH - MARGIN_LEFT - 20) / (len(rows) - 1)
    points = [
        {
            "x": round(MARGIN_LEFT + index * step, 1),
            "y": round(16 + float(high - number) * scale, 1),
            "tip": f"{rows[index][0]}: {rows[index][2]}",
        }
        for index, number in enumerate(numbers)
    ]
    ticks = [
        {"y": round(16 + float(high - number) * scale, 1), "text": f"{number:,.0f}"}
        for number in sorted({low, high, (low + high) / 2})
    ]
    return {
        "kind": "line", "title": title, "width": WIDTH, "height": LINE_HEIGHT, "points": points,
        "path": " ".join(f"{p['x']},{p['y']}" for p in points), "ticks": ticks,
        "left": MARGIN_LEFT, "right": WIDTH - 20, "first": rows[0][0], "last": rows[-1][0],
        "axis_y": LINE_HEIGHT - 12,
    }

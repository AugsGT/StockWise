"""Price, discount and tax arithmetic. Pure functions, rounded half up to cents."""

from apps.core.values import money


def line_amounts(quantity, unit_price, discount, tax_percent, prices_include_tax):
    gross = money(quantity * unit_price)
    net = gross - discount
    if prices_include_tax:
        tax = money(net - net / (1 + tax_percent / 100))
        total = net
    else:
        tax = money(net * tax_percent / 100)
        total = net + tax
    return {"gross": gross, "discount": discount, "tax_amount": tax, "line_total": total}


def refund_amount(line_total, line_qty, already_qty, already_refunded, returning_qty):
    """The share of what was paid. Returning the last unit takes any rounding remainder."""
    returned = already_qty + returning_qty
    if returned >= line_qty:
        return line_total - already_refunded
    return max(money(line_total * returned / line_qty) - already_refunded, money(0))

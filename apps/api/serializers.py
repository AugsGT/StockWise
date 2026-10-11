"""Turns records into plain dictionaries. Costs are shown only to stock roles."""


def user(item):
    return {"id": item.id, "username": item.username, "role": item.role,
            "permissions": sorted(item.perms_list)}


def product(item, viewer, available=None):
    data = {
        "id": item.id, "sku": item.sku, "name": item.name, "status": item.status,
        "category": item.category.name, "category_id": item.category_id,
        "brand": item.brand.name if item.brand else None,
        "unit": item.unit.name, "decimal_places": item.unit.decimal_places,
        "sell_price": item.sell_price, "tax_percent": item.tax_rate.percent,
        "barcodes": [b.barcode for b in item.barcodes.all()],
    }
    if available is not None:
        data["available"] = available
    if viewer.can("stock.view"):
        data.update(
            default_cost=item.default_cost, safety_stock=item.safety_stock, reorder_point=item.reorder_point,
            tracks_expiry=item.tracks_expiry, min_shelf_life_days=item.min_shelf_life_days,
            restock_returns=item.restock_returns,
        )
    return data


def supplier(item):
    return {name: getattr(item, name) for name in
            ("id", "name", "contact", "phone", "email", "address", "tax_id", "default_lead_time_days", "is_active")}


def supplier_product(link):
    return {
        "supplier_id": link.supplier_id, "supplier": link.supplier.name, "product_id": link.product_id,
        "product": link.product.name, "supplier_sku": link.supplier_sku, "unit_cost": link.unit_cost,
        "lead_time_days": link.lead_time_days, "min_order_qty": link.min_order_qty,
        "order_multiple": link.order_multiple, "is_preferred": link.is_preferred,
    }


def batch(item):
    return {
        "id": item.id, "product_id": item.product_id, "product": item.product.name,
        "batch_number": item.batch_number, "mfg_date": item.mfg_date, "expiry_date": item.expiry_date,
        "received_at": item.received_at, "unit_cost": item.unit_cost, "qty_received": item.qty_received,
        "qty_remaining": item.qty_remaining, "hold_status": item.hold_status,
    }


def movement(item):
    return {
        "id": item.id, "type": item.movement_type, "quantity": item.quantity,
        "balance_after": item.balance_after, "occurred_at": item.occurred_at, "user": item.actor.username,
    }


def receipt(item):
    return {
        "id": item.id, "number": item.number, "kind": item.kind, "status": item.status,
        "supplier_id": item.supplier_id, "purchase_order_id": item.purchase_order_id,
        "supplier_ref": item.supplier_ref, "received_at": item.received_at,
        "lines": [
            {"id": line.id, "product_id": line.product_id, "qty": line.qty, "unit_cost": line.unit_cost,
             "batch_number": line.batch_number, "expiry_date": line.expiry_date}
            for line in item.lines.all()
        ],
    }


def sale(item):
    return {
        "id": item.id, "receipt_number": item.receipt_number, "status": item.status,
        "sold_at": item.sold_at, "business_date": item.business_date, "cashier": item.cashier.username,
        "subtotal": item.subtotal, "discount_total": item.discount_total, "tax_total": item.tax_total,
        "grand_total": item.grand_total, "prices_include_tax": item.prices_include_tax,
        "lines": [
            {
                "id": line.id, "product_id": line.product_id, "product": line.product.name, "qty": line.qty,
                "unit_price": line.unit_price, "discount": line.discount, "tax_amount": line.tax_amount,
                "line_total": line.line_total,
                "allocations": [
                    {"id": a.id, "batch_id": a.batch_id, "batch_number": a.batch.batch_number, "qty": a.qty}
                    for a in line.allocations.all()
                ],
            }
            for line in item.lines.all()
        ],
        "payments": [
            {"direction": p.direction, "method": p.method, "amount": p.amount, "tendered": p.tendered,
             "reference": p.reference}
            for p in item.payments.all()
        ],
    }


def sale_return(item):
    return {
        "id": item.id, "number": item.number, "sale_id": item.sale_id, "refund_total": item.refund_total,
        "business_date": item.business_date, "reason": item.reason,
        "lines": [
            {"allocation_id": r.allocation_id, "qty": r.qty, "disposition": r.disposition,
             "refund_amount": r.refund_amount, "target_batch_id": r.target_batch_id}
            for r in item.lines.all()
        ],
    }


def order(item):
    return {
        "id": item.id, "number": item.number, "supplier_id": item.supplier_id, "supplier": item.supplier.name,
        "status": item.status, "origin": item.origin, "version": item.version, "note": item.note,
        "expected_date": item.expected_date, "created_at": item.created_at,
        "lines": [
            {"id": line.id, "product_id": line.product_id, "product": line.product.name,
             "ordered_qty": line.ordered_qty, "received_qty": line.received_qty, "unit_cost": line.unit_cost}
            for line in item.lines.all()
        ],
    }


def recommendation(row):
    return {
        "id": row.id, "product_id": row.product_id, "product": row.product.name,
        "supplier_id": row.supplier_id, "supplier": row.supplier.name if row.supplier else None,
        "lead_days": row.lead_days, "forecast_qty": row.forecast_qty, "forecast_source": row.forecast_source,
        "safety_stock": row.safety_stock, "available": row.available, "outstanding": row.outstanding,
        "raw_qty": row.raw_qty, "suggested_qty": row.suggested_qty, "flags": row.flags,
        "ordered": row.po_line_id is not None,
    }


def assistant_message(item):
    return {
        "id": item.id, "role": item.role, "content": item.content, "tool_results": item.tool_results,
        "provider": item.provider, "created_at": item.created_at,
    }


def pending_action(item):
    return {
        "id": item.id, "status": item.status, "preview": item.preview, "created_at": item.created_at,
        "expires_at": item.expires_at, "purchase_order_id": item.result_po_id,
    }


def alert(item):
    return {
        "id": item.id, "batch_id": item.batch_id, "product": item.batch.product.name,
        "batch_number": item.batch.batch_number, "expiry_date": item.batch.expiry_date,
        "threshold_days": item.threshold_days, "days_left": item.days_left, "risk_level": item.risk_level,
        "excess_qty": item.excess_qty, "status": item.status, "decision": item.decision,
    }


def stocktake(session, viewer):
    reviewer = viewer.can("stocktake.manage")
    lines = []
    for line in session.lines.all():
        data = {
            "id": line.id, "product_id": line.product_id, "product": line.product.name,
            "batch_id": line.batch_id,
            "batch_number": line.batch.batch_number if line.batch else line.found_batch_number,
            "counted_qty": line.counted_qty, "decision": line.decision, "found": line.found,
        }
        # Counters must not see what the system expects.
        if reviewer:
            data.update(expected_at_count=line.expected_at_count, variance=line.variance, reason=line.reason)
        lines.append(data)
    return {"id": session.id, "name": session.name, "status": session.status,
            "started_at": session.started_at, "lines": lines}

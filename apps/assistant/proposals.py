"""Draft purchase orders proposed by the assistant and confirmed by a person.

A proposal creates no order. Only the signed-in user who asked for it can confirm it,
from the web page or the API, and confirmation creates a DRAFT that still needs approval.
No tool can reach `confirm`.
"""

from datetime import timedelta

from django.db import transaction

from apps.accounts.roles import require
from apps.assistant.models import PendingAction
from apps.audit.services import record
from apps.core import clock, idempotency, values
from apps.core.errors import Conflict, ServiceError, get_or_404
from apps.procurement import replenishment, services as orders
from apps.procurement.models import PurchaseOrder, POLine
from apps.suppliers.models import Supplier, SupplierProduct

TOOL = "create_draft_purchase_order"
EXPIRY_MINUTES = 15


def _open_orders(product_ids):
    """Ids of the orders, drafts included, that still expect any of these products."""
    open_statuses = [PurchaseOrder.DRAFT, *PurchaseOrder.OUTSTANDING]
    return set(
        POLine.objects.filter(product_id__in=product_ids, purchase_order__status__in=open_statuses)
        .values_list("purchase_order_id", flat=True)
    )


def _preview(supplier_id, lines, note):
    """Validates a proposal against current data. Returns (preview, warnings)."""
    supplier = get_or_404(Supplier.objects, id=supplier_id)
    if not supplier.is_active:
        raise ServiceError(f"{supplier.name} is not active.")
    links = {
        link.product_id: link
        for link in SupplierProduct.objects.filter(
            supplier=supplier, product_id__in=[line["product_id"] for line in lines]
        )
    }
    for line in lines:
        if line["product_id"] not in links:
            raise ServiceError(f"Product {line['product_id']} is not linked to {supplier.name}.")
    priced = orders.priced_lines(supplier, [
        {"product_id": line["product_id"], "qty": line["quantity"], "unit_cost": ""} for line in lines
    ])
    ids = [line["product"].id for line in priced]
    suggested = {row["product"].id: row["suggested_qty"] for row in replenishment.calculate(
        replenishment.Product.objects.filter(id__in=ids, status=replenishment.Product.ACTIVE)
    )}
    drafted = set(
        POLine.objects.filter(product_id__in=ids, purchase_order__status=PurchaseOrder.DRAFT)
        .values_list("product_id", flat=True)
    )
    warnings, shown, total = [], [], values.ZERO
    for line in priced:
        product, quantity, link = line["product"], line["ordered_qty"], links[line["product"].id]
        if quantity < link.min_order_qty:
            warnings.append(f"{product.name}: below the minimum order of {link.min_order_qty.normalize():f}.")
        if quantity % link.order_multiple:
            warnings.append(f"{product.name}: not a multiple of {link.order_multiple.normalize():f}.")
        if quantity != suggested.get(product.id, values.ZERO):
            warnings.append(
                f"{product.name}: differs from the current suggestion of "
                f"{suggested.get(product.id, values.ZERO).normalize():f}."
            )
        if product.id in drafted:
            warnings.append(f"{product.name}: already on an open draft order.")
        cost = values.money(quantity * line["unit_cost"])
        total += cost
        shown.append({
            "product_id": product.id, "name": product.name, "quantity": f"{quantity.normalize():f}",
            "unit": product.unit.name, "unit_cost": str(line["unit_cost"].quantize(values.Decimal("0.0001"))),
            "line_cost": str(cost),
        })
    preview = {
        "supplier_id": supplier.id, "supplier": supplier.name, "lines": shown,
        "total_cost": str(values.money(total)), "note": note,
    }
    return preview, warnings


@transaction.atomic
def propose(user, supplier_id, lines, note=""):
    require(user, "po.manage")
    note = values.text(note, "note", 500)
    preview, warnings = _preview(supplier_id, lines, note)
    now = clock.now()
    # The orders the user was warned about. A later one stops the confirmation.
    seen = sorted(_open_orders([line["product_id"] for line in lines]))
    action = PendingAction.objects.create(
        user=user, tool=TOOL,
        arguments={"supplier_id": supplier_id, "lines": lines, "note": note, "open_orders": seen},
        preview={**preview, "warnings": warnings}, created_at=now,
        expires_at=now + timedelta(minutes=EXPIRY_MINUTES),
    )
    record(user, "assistant.action_proposed", action, after=preview)
    return action, preview, warnings


def pending(user):
    return PendingAction.objects.filter(
        user=user, status=PendingAction.PENDING, expires_at__gt=clock.now()
    )


def _locked(user, action_id):
    # Another user's proposal does not exist as far as this user is concerned.
    return get_or_404(PendingAction.objects.select_for_update().filter(user=user), id=action_id)


def confirm(user, action_id):
    """Creates the draft order. Confirming again returns the same order."""
    require(user, "po.manage")
    with transaction.atomic():
        action = _locked(user, action_id)
        if action.status == PendingAction.CONFIRMED:
            return action.result_po
        if action.status == PendingAction.PENDING and action.expires_at > clock.now():
            return _create(user, action)
        if action.status == PendingAction.PENDING:
            action.status = PendingAction.EXPIRED
            action.save(update_fields=["status"])
    raise Conflict("This proposal is no longer open. Ask for a new one.", code="PROPOSAL_CLOSED")


def _create(user, action):
    arguments = action.arguments
    preview, _ = _preview(arguments["supplier_id"], arguments["lines"], arguments["note"])
    shown = {key: value for key, value in action.preview.items() if key != "warnings"}
    if preview != shown:
        raise Conflict(
            "Products or costs changed since this proposal. Ask for a new one.", code="PROPOSAL_CHANGED"
        )
    # The same lock as replenishment.create_drafts, so two confirmations cannot both pass.
    idempotency.lock("replenishment", "drafts")
    if _open_orders([line["product_id"] for line in preview["lines"]]) - set(arguments.get("open_orders", [])):
        raise Conflict(
            "Another order for one of these products was made since this proposal. Check it, then ask "
            "for a new proposal if more is needed.", code="PROPOSAL_CHANGED",
        )
    order = orders.create_order(
        user, supplier_id=preview["supplier_id"], note=preview["note"], origin="ASSISTANT",
        idempotency_key=f"assistant-{action.id}",
        lines=[
            {"product_id": line["product_id"], "qty": line["quantity"], "unit_cost": line["unit_cost"]}
            for line in preview["lines"]
        ],
    )
    action.status = PendingAction.CONFIRMED
    action.result_po = order
    action.save(update_fields=["status", "result_po"])
    record(user, "assistant.action_confirmed", action, after={"purchase_order": order.number})
    return order


@transaction.atomic
def reject(user, action_id):
    require(user, "po.manage")
    action = _locked(user, action_id)
    if action.status == PendingAction.CONFIRMED:
        raise Conflict("This proposal was already confirmed.", code="PROPOSAL_CLOSED")
    action.status = PendingAction.REJECTED
    action.save(update_fields=["status"])
    record(user, "assistant.action_rejected", action)
    return action

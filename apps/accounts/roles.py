"""The permission matrix from docs/design/PRODUCT_REQUIREMENTS.md section 3, as code."""

import logging

from apps.core.errors import PermissionDenied

logger = logging.getLogger("store.permissions")

ADMIN, MANAGER, CASHIER, STOCK = "ADMIN", "MANAGER", "CASHIER", "STOCK"
CHOICES = [
    (ADMIN, "Administrator"),
    (MANAGER, "Manager"),
    (CASHIER, "Cashier"),
    (STOCK, "Inventory staff"),
]

_A = (ADMIN,)
_AM = (ADMIN, MANAGER)
_AMC = (ADMIN, MANAGER, CASHIER)
_AMS = (ADMIN, MANAGER, STOCK)
_ALL = (ADMIN, MANAGER, CASHIER, STOCK)

PERMISSIONS = {
    "users.manage": _A,
    "settings.manage": _A,
    "audit.view": _AM,
    "catalog.view": _ALL,
    "catalog.manage": _AM,
    "suppliers.view": _AMS,
    "suppliers.manage": _AM,
    "stock.view": _AMS,
    "stock.adjust": _AM,
    "receipt.post": _AMS,
    "receipt.override": _AM,
    "receipt.reverse": _AM,
    "batch.quarantine": _AMS,
    "batch.release": _AM,
    "wastage.record": _AMS,
    "wastage.approve": _AM,
    "sales.sell": _AMC,
    "sales.view": _AMC,
    "sales.discount_override": _AM,
    "sales.return": _AMC,
    "sales.return_override": _AM,
    "sales.cancel": _AM,
    "expiry.manage": _AM,
    "stocktake.count": _AMS,
    "stocktake.manage": _AM,
    # Inventory staff read orders so they can receive deliveries against them.
    "po.view": _AMS,
    "po.manage": _AM,
    "po.approve": _AM,
    "reports.view": _AM,
    "forecast.view": _AM,
    "assistant.use": _AM,
}


def allows(role, permission):
    return role in PERMISSIONS[permission]


def permissions_for(role):
    return frozenset(name for name, allowed in PERMISSIONS.items() if role in allowed)


def require(user, permission):
    """Raises unless the user holds the permission. Every service starts here."""
    if user is None or not user.is_authenticated or not user.can(permission):
        logger.warning("permission denied: user=%s permission=%s", getattr(user, "id", None), permission)
        raise PermissionDenied("You do not have permission to do this.", details={"permission": permission})

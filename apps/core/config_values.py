"""Business settings: every rule a store owner may need to change.

The defaults are conservative working assumptions (see docs/design/ARCHITECTURAL_DECISIONS.md).
"""

from decimal import Decimal, InvalidOperation

from django.db import transaction

from apps.accounts.roles import require
from apps.audit.services import record
from apps.core.errors import ServiceError
from apps.core.models import Setting

# key: (type, default, description)
DEFINITIONS = {
    "prices_include_tax": ("bool", True, "Shelf prices already include tax"),
    "expiry_alert_days": ("int_list", [30, 14, 7], "Days before expiry at which alerts are raised"),
    "expiry_risk_high": ("share", "0.5", "Share of a batch unlikely to sell that counts as high risk"),
    "expiry_risk_medium": ("share", "0.2", "Share of a batch unlikely to sell that counts as medium risk"),
    "cashier_discount_limit_percent": ("decimal", "0", "Largest discount a cashier may give, in percent"),
    "cashier_return_limit": ("decimal", "0", "Largest refund a cashier may give without a manager"),
    "return_window_days": ("int", 7, "Days after a sale during which a cashier may accept a return"),
    "wastage_approval_limit": ("decimal", "0", "Largest wastage cost inventory staff may record alone"),
    "over_receipt_tolerance_percent": ("decimal", "0", "Over-delivery accepted without a manager"),
    "default_lead_time_days": ("int", 7, "Lead time used when a supplier has none"),
    "review_period_days": ("int", 0, "Extra days of demand added to the lead time when reordering"),
    "subtract_projected_waste": ("bool", False, "Reorder: ignore stock expected to expire unsold"),
    "forecast_stale_days": ("int", 2, "Forecasts older than this are not used"),
    "supplier_metrics_min_orders": ("int", 3, "Completed orders needed before supplier metrics show"),
    "assistant_daily_question_limit": ("int", 50, "Questions each user may send to the language model per day"),
}


def _check(key, value):
    kind = DEFINITIONS[key][0]
    if kind == "bool":
        if str(value).lower() in ("true", "false"):
            return str(value).lower() == "true"
    elif kind == "int":
        if str(value).strip().isdecimal() and int(value) <= 3650:
            return int(value)
    elif kind in ("decimal", "share"):
        try:
            number = Decimal(str(value).strip())
        except InvalidOperation:
            number = None
        upper = 1 if kind == "share" else 10**9
        if number is not None and number.is_finite() and 0 <= number <= upper:
            return str(number)
    elif kind == "int_list":
        parts = value if isinstance(value, list) else str(value).split(",")
        if parts and all(str(p).strip().isdecimal() and 0 < int(p) <= 3650 for p in parts):
            return sorted({int(p) for p in parts}, reverse=True)
    raise ServiceError(f"Invalid value for {key}.", details={"field": key})


def get(key):
    kind, default, _ = DEFINITIONS[key]
    row = Setting.objects.filter(key=key).first()
    value = row.value if row else default
    return Decimal(value) if kind in ("decimal", "share") else value


def all_settings():
    stored = {row.key: row.value for row in Setting.objects.all()}
    return [
        {"key": key, "kind": kind, "value": stored.get(key, default), "default": default, "description": description}
        for key, (kind, default, description) in DEFINITIONS.items()
    ]


@transaction.atomic
def set_value(user, key, value):
    require(user, "settings.manage")
    if key not in DEFINITIONS:
        raise ServiceError("Unknown setting.")
    value = _check(key, value)
    previous = Setting.objects.filter(key=key).first()
    before = previous.value if previous else DEFINITIONS[key][1]
    if before == value:
        return
    row, _ = Setting.objects.update_or_create(key=key, defaults={"value": value, "updated_by": user})
    record(user, "setting.changed", row, before={key: before}, after={key: value})

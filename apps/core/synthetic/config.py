"""What one generation run is made of."""

from dataclasses import asdict, dataclass
from datetime import date

from apps.core.errors import ServiceError
from apps.core.idempotency import request_hash
from apps.core.synthetic import GENERATOR_VERSION

SCENARIOS = (
    "supplier_disruption", "demand_spike", "expiry_exposure", "slow_moving",
    "stock_out", "cost_increase", "inventory_discrepancy", "promotion",
)
# days, products, suppliers, sales per day
SIZES = {
    "small": (60, 40, 4, 33),
    "demo": (365, 150, 10, 55),
    "large": (730, 500, 20, 137),
}


@dataclass(frozen=True)
class Config:
    seed: int
    end_date: date  # the last day with activity
    days: int
    products: int
    suppliers: int
    sales_per_day: int
    scenarios: tuple = SCENARIOS

    def __post_init__(self):
        limits = {"days": (14, 1100), "products": (20, 600), "suppliers": (3, 30), "sales_per_day": (1, 500)}
        for name, (low, high) in limits.items():
            if not low <= getattr(self, name) <= high:
                raise ServiceError(f"{name} must be between {low} and {high}.")
        if self.seed < 0:
            raise ServiceError("seed cannot be negative.")
        unknown = set(self.scenarios) - set(SCENARIOS)
        if unknown:
            raise ServiceError(f"Unknown scenarios: {', '.join(sorted(unknown))}.")

    def as_dict(self):
        data = asdict(self)
        data["end_date"] = str(self.end_date)
        data["scenarios"] = list(self.scenarios)
        return data

    def digest(self):
        return request_hash({"version": GENERATOR_VERSION, **self.as_dict()})

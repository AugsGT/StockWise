"""Runs one generation from an empty database to a validated history."""

import json
from datetime import timedelta
from pathlib import Path

import numpy as np

from apps.catalog.models import Category, Product
from apps.core import clock
from apps.core.errors import ServiceError
from apps.core.models import Setting
from apps.core.synthetic import GENERATOR_VERSION, catalogue, validation
from apps.core.synthetic.scenarios import Scenarios
from apps.core.synthetic.simulation import Simulation, moment
from apps.expiry import services as expiry
from apps.forecasting import stats
from apps.procurement import replenishment
from apps.procurement.models import PurchaseOrder
from apps.sales.models import Sale
from apps.suppliers.models import Supplier

MARKER = "synthetic_run"
BUSINESS_MODELS = [Category, Product, Supplier, Sale, PurchaseOrder]


def check_empty():
    """Generation starts only from a database without business records."""
    row = Setting.objects.filter(key=MARKER).first()
    if row:
        raise ServiceError(
            f"A generated history already exists here (seed {row.value['config']['seed']}, "
            f"status {row.value['status']}). Reset the demonstration database first."
        )
    if any(model.objects.exists() for model in BUSINESS_MODELS):
        raise ServiceError("This database holds records the generator did not create. Nothing was changed.")


def _mark(admin, config, status, **extra):
    value = {
        "generator_version": GENERATOR_VERSION, "config": config.as_dict(), "config_hash": config.digest(),
        "status": status, **extra,
    }
    Setting.objects.update_or_create(key=MARKER, defaults={"value": value, "updated_by": admin})


def run(config, folder, progress=lambda text: None):
    """Generates, validates and writes the report to `folder`. Returns the report."""
    check_empty()
    # Separate streams: a change in one area does not shift the others.
    catalogue_rng, demand_rng, event_rng = (np.random.default_rng([config.seed, n]) for n in range(3))
    first_day = config.end_date - timedelta(days=config.days - 1)

    with clock.freeze(moment(first_day, 4)):
        admin, manager, stock, cashiers = catalogue.create_staff()
        _mark(admin, config, "RUNNING")
        progress("Creating suppliers and products.")
        profiles = catalogue.create_suppliers(manager, config.suppliers, catalogue_rng)
        categories, items = catalogue.create_products(manager, config, profiles, catalogue_rng)
    store = catalogue.Store(admin, manager, stock, cashiers, categories, profiles, items)
    scenarios = Scenarios(config, store)
    simulation = Simulation(config, store, scenarios, demand_rng, event_rng)
    simulation.opening_stock()

    step = max(1, config.days // 20)
    for day in range(config.days):
        simulation.run_day(day)
        if (day + 1) % step == 0 or day + 1 == config.days:
            progress(f"Day {day + 1} of {config.days}: {Sale.objects.count()} sales.")

    progress("Expiry alerts, daily statistics and reorder suggestions.")
    with clock.freeze(moment(config.end_date + timedelta(days=1), 6)):
        expiry.run_check()
        stats.rebuild()
        replenishment.run(manager, "syn-final-replenishment")

    progress("Validating.")
    truth = scenarios.ground_truth()
    report = {
        "config": config.as_dict(),
        "generator_version": GENERATOR_VERSION,
        "counts": validation.counts(),
        "integrity": validation.integrity(),
        "scenarios": validation.scenario_checks(truth, config),
        "fingerprint": validation.fingerprint(),
    }
    report["passed"] = all(check["passed"] for check in report["integrity"] + report["scenarios"])
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ground_truth.json").write_text(json.dumps(truth, indent=2), encoding="utf-8")
    (folder / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (folder / "report.md").write_text(markdown(report), encoding="utf-8")
    _mark(admin, config, "COMPLETE" if report["passed"] else "FAILED", fingerprint=report["fingerprint"])
    return report


def markdown(report):
    config = report["config"]
    lines = [
        "# SYNTHETIC data generation report", "",
        "All records are invented. They are not customer or store transactions.", "",
        f"Seed {config['seed']}, {config['days']} days ending {config['end_date']}, "
        f"generator version {report['generator_version']}.",
        f"Result: **{'passed' if report['passed'] else 'FAILED'}**", "",
        "## Records", "", "| Table | Rows |", "|---|---|",
        *[f"| {name} | {count} |" for name, count in report["counts"].items()],
        "", "## Integrity", "", "| Check | Result |", "|---|---|",
        *[
            f"| {c['check']} | {'passed' if c['passed'] else f'FAILED ({c['failures']} rows)'} |"
            for c in report["integrity"]
        ],
        "", "## Scenarios", "", "| Scenario | Result | Evidence |", "|---|---|---|",
        *[
            f"| {c['check']} | {'seen' if c['passed'] else 'NOT SEEN'} | {c['evidence']} |"
            for c in report["scenarios"]
        ],
        "", f"Content fingerprint: `{report['fingerprint']}`", "",
    ]
    return "\n".join(lines)

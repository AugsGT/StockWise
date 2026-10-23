"""The synthetic data generator: integrity, repeatability, ground truth and safety."""

import json
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction

from apps.catalog.models import Product
from apps.core import clock
from apps.core.errors import ServiceError
from apps.core.models import Setting
from apps.core.synthetic import generate, validation
from apps.core.synthetic.config import SCENARIOS, Config
from apps.forecasting.stats import data_source
from apps.sales.models import Sale


def config(**changes):
    values = {
        "seed": 7, "end_date": clock.today() - timedelta(days=1), "days": 21, "products": 40,
        "suppliers": 3, "sales_per_day": 8, **changes,
    }
    return Config(**values)


class Undo(Exception):
    pass


def generate_and_undo(settings, folder):
    """Runs the generator, returns its report and rolls everything back."""
    try:
        with transaction.atomic():
            report = generate.run(settings, folder)
            raise Undo
    except Undo:
        return report


def test_history_is_valid_and_described(db, tmp_path):
    report = generate.run(config(), tmp_path)

    assert [c["check"] for c in report["integrity"] if not c["passed"]] == []
    assert report["counts"]["sale"] == Sale.objects.count() > 50
    assert data_source() == "SYNTHETIC"
    truth = json.loads((tmp_path / "ground_truth.json").read_text(encoding="utf-8"))
    assert [s["type"] for s in truth["scenarios"]] == list(SCENARIOS)
    known = set(Product.objects.values_list("sku", flat=True))
    for scenario in truth["scenarios"]:
        assert scenario["products"], scenario["type"]
        assert {p["sku"] for p in scenario["products"]} <= known
    # The ground truth stays out of the database, where the assistant could read it.
    stored = json.dumps(Setting.objects.get(key=generate.MARKER).value)
    assert "expected_detection" not in stored
    assert "SYNTHETIC" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_same_seed_gives_the_same_history_and_another_seed_does_not(db, tmp_path):
    first = generate_and_undo(config(), tmp_path / "a")
    again = generate_and_undo(config(), tmp_path / "b")
    other = generate_and_undo(config(seed=8), tmp_path / "c")

    assert first["fingerprint"] == again["fingerprint"]
    assert first["counts"] == again["counts"]
    assert first["fingerprint"] != other["fingerprint"]


def test_integrity_check_notices_a_broken_total(db, tmp_path, monkeypatch):
    generate.run(config(), tmp_path)
    monkeypatch.setitem(validation.INTEGRITY, "broken", "SELECT id FROM sale LIMIT 2")

    broken = {c["check"]: c for c in validation.integrity()}["broken"]

    assert broken == {"check": "broken", "passed": False, "failures": 2}


def test_second_run_is_refused(db, tmp_path):
    generate.run(config(), tmp_path)
    sales = Sale.objects.count()

    with pytest.raises(ServiceError, match="already exists"):
        generate.run(config(), tmp_path)
    assert Sale.objects.count() == sales


def test_a_database_with_other_records_is_refused(shop, tmp_path):
    shop.product()

    with pytest.raises(ServiceError, match="did not create"):
        generate.run(config(), tmp_path)


@pytest.mark.parametrize("command", ["generate_retail_data", "demo_database"])
def test_commands_refuse_a_database_not_named_demo(db, command):
    with pytest.raises(CommandError, match="_demo"):
        call_command(command)


@pytest.mark.parametrize("changes", [{"days": 5}, {"seed": -1}, {"scenarios": ("nonsense",)}])
def test_bad_settings_are_refused(changes):
    with pytest.raises(ServiceError):
        config(**changes)

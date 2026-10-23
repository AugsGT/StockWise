"""Fills an empty demonstration database with SYNTHETIC retail history."""

from dataclasses import replace
from datetime import date, timedelta
from time import monotonic

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from apps.core import clock
from apps.core.errors import ServiceError
from apps.core.synthetic import generate
from apps.core.synthetic.config import SCENARIOS, SIZES, Config

SUFFIX = "_demo"


class Command(BaseCommand):
    help = (
        "Generate SYNTHETIC retail data. Runs only on a database whose name ends in _demo; "
        "create one first with the demo_database command."
    )

    def add_arguments(self, parser):
        parser.add_argument("--size", choices=SIZES, default="small")
        parser.add_argument("--seed", type=int, default=42)
        parser.add_argument("--end-date", type=date.fromisoformat, help="Last day of history (default: yesterday).")
        parser.add_argument("--days", type=int)
        parser.add_argument("--products", type=int)
        parser.add_argument("--suppliers", type=int)
        parser.add_argument("--sales-per-day", type=int)
        parser.add_argument("--scenarios", default="all", help=f"all, none, or a list of: {', '.join(SCENARIOS)}")

    def handle(self, *args, **options):
        name = connection.settings_dict["NAME"]
        if not name.endswith(SUFFIX):
            raise CommandError(
                f"The database is '{name}'. Synthetic data goes only into a database ending in {SUFFIX}: "
                f"set DB_NAME, for example DB_NAME=store{SUFFIX}."
            )
        yesterday = clock.today() - timedelta(days=1)
        end_date = options["end_date"] or yesterday
        if end_date > yesterday:
            raise CommandError("--end-date must be in the past.")
        days, products, suppliers, sales_per_day = SIZES[options["size"]]
        chosen = {"all": SCENARIOS, "none": ()}.get(
            options["scenarios"], tuple(s.strip() for s in options["scenarios"].split(",") if s.strip())
        )
        try:
            config = Config(
                seed=options["seed"], end_date=end_date, days=days, products=products,
                suppliers=suppliers, sales_per_day=sales_per_day, scenarios=chosen,
            )
            changes = {
                key: options[key] for key in ("days", "products", "suppliers", "sales_per_day")
                if options[key] is not None
            }
            config = replace(config, **changes)
            folder = settings.BASE_DIR / "var" / "synthetic" / f"{name}-seed{config.seed}-{config.digest()[:8]}"
            started = monotonic()
            report = generate.run(
                config, folder,
                lambda text: self.stdout.write(f"[{monotonic() - started:7.1f}s] {text}"),
            )
        except ServiceError as error:
            raise CommandError(error.message)
        self.stdout.write(generate.markdown(report))
        self.stdout.write(f"Report and ground truth: {folder}")
        if not report["passed"]:
            raise CommandError("Validation failed. Do not use this data for evaluation.")

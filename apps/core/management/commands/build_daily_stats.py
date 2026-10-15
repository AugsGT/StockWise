"""Stores the daily sales and stock figures. Safe to run again."""

from django.core.management.base import BaseCommand
from django.utils.dateparse import parse_date

from apps.core.jobs import job_run
from apps.forecasting import stats


class Command(BaseCommand):
    help = "Rebuild the daily product figures from the ledger and sales."

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="start", type=parse_date, help="First day, YYYY-MM-DD.")

    def handle(self, *args, **options):
        with job_run("build_daily_stats") as job:
            job["message"] = f"{stats.rebuild(options['start'])} row(s) stored."
        self.stdout.write(job["message"])

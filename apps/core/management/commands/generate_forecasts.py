"""Stores today's forecast from the active model. Schedule daily."""

from django.core.management.base import BaseCommand

from apps.core.jobs import job_run
from apps.forecasting import services


class Command(BaseCommand):
    help = "Generate forecasts with the active model. Does nothing without one."

    def handle(self, *args, **options):
        with job_run("generate_forecasts") as job:
            count = services.generate_forecasts()
            job["message"] = (
                f"{count} forecast value(s) stored." if count
                else "No active model: the moving average is in use."
            )
        self.stdout.write(job["message"])

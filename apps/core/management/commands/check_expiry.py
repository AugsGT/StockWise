"""Raises expiry alerts. Schedule daily."""

from django.core.management.base import BaseCommand

from apps.core.jobs import job_run
from apps.expiry import services


class Command(BaseCommand):
    help = "Raise alerts for stock that is expiring or expired."

    def handle(self, *args, **options):
        with job_run("check_expiry") as job:
            result = services.run_check()
            job["message"] = f"{result['new_alerts']} new alert(s)."
        self.stdout.write(job["message"])

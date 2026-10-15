"""Compares every batch balance with its ledger. Schedule daily."""

from django.core.management.base import BaseCommand, CommandError

from apps.core.jobs import job_run
from apps.inventory import queries


class Command(BaseCommand):
    help = "Check that every batch balance matches its stock movements."

    def handle(self, *args, **options):
        with job_run("reconcile_stock") as job:
            mismatches = queries.reconcile()
            if mismatches:
                numbers = ", ".join(str(row["batch_id"]) for row in mismatches[:20])
                raise CommandError(f"{len(mismatches)} batch(es) differ from the ledger: {numbers}")
            job["message"] = "All batch balances match the ledger."
        self.stdout.write(job["message"])

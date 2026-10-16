"""Fills an empty installation with made-up history, for trying the system only."""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User
from apps.core import demo
from apps.core.errors import ServiceError


class Command(BaseCommand):
    help = "Load SYNTHETIC demonstration data. Never use this on a real store database."

    def add_arguments(self, parser):
        parser.add_argument("--admin", required=True, help="Username of an existing administrator.")
        parser.add_argument("--days", type=int, default=200)

    def handle(self, *args, **options):
        admin = User.objects.filter(username=options["admin"]).first()
        if admin is None:
            raise CommandError("No such user. Create an administrator with createsuperuser first.")
        if not 1 <= options["days"] <= 730:
            raise CommandError("--days must be between 1 and 730.")
        try:
            result = demo.load(admin, options["days"])
        except ServiceError as error:
            raise CommandError(error.message)
        self.stdout.write(
            f"Loaded SYNTHETIC data: {result['products']} products over {result['days']} days."
        )

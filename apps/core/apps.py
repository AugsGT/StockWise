from django.apps import AppConfig
from django.db.models.signals import post_migrate


class CoreConfig(AppConfig):
    name = "apps.core"
    label = "core"

    def ready(self):
        from apps.core.db_roles import grant_after_migrate

        # Runs once per migrate, after every app's tables exist.
        post_migrate.connect(grant_after_migrate, sender=self)

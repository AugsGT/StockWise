from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models

from apps.accounts import roles


class StoreUserManager(UserManager):
    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("role", roles.ADMIN)
        return super().create_superuser(username, email, password, **extra_fields)


class User(AbstractUser):
    role = models.CharField(max_length=10, choices=roles.CHOICES, default=roles.CASHIER)
    failed_logins = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)

    objects = StoreUserManager()

    class Meta:
        db_table = "user"
        ordering = ["username"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(role__in=[role for role, _ in roles.CHOICES]), name="user_role_valid"
            )
        ]

    def can(self, permission):
        return self.is_active and roles.allows(self.role, permission)

    @property
    def perms_list(self):
        """Used by templates: {% if "stock.view" in user.perms_list %}."""
        return roles.permissions_for(self.role) if self.is_active else frozenset()


class ApiToken(models.Model):
    """A personal token for API and MCP clients. Only its hash is stored."""

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="api_tokens")
    name = models.CharField(max_length=60)
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "api_token"
        ordering = ["-id"]

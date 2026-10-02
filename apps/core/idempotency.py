"""Safe retries. Call `find_replay` first inside the transaction."""

import hashlib
import json

from django.db import connection

from apps.core.errors import Conflict, ServiceError


def lock(operation, key):
    """Holds a transaction-level lock so concurrent duplicates wait their turn."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"{operation}:{key}"])


def request_hash(payload):
    canonical = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def find_replay(model, operation, key, digest, user, user_field):
    """Returns the earlier result for this key, or None if the operation is new."""
    if not isinstance(key, str) or not key.strip() or len(key) > 100 or "\x00" in key:
        raise ServiceError("An idempotency key of at most 100 characters is required.")
    lock(operation, key)
    existing = model.objects.filter(idempotency_key=key).first()
    if existing is None:
        return None
    if existing.request_hash != digest or getattr(existing, f"{user_field}_id") != user.id:
        raise Conflict("This key was already used for a different request.", code="IDEMPOTENCY_CONFLICT")
    return existing

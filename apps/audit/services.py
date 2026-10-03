import json

from django.core.serializers.json import DjangoJSONEncoder

from apps.audit.models import AuditEvent
from apps.core import clock, context


def _plain(data):
    return None if data is None else json.loads(json.dumps(data, cls=DjangoJSONEncoder))


def record(actor, action, entity=None, *, before=None, after=None, reason=""):
    """Writes one audit event inside the caller's transaction."""
    return AuditEvent.objects.create(
        occurred_at=clock.now(),
        actor=actor if actor is not None and actor.pk else None,
        channel=context.channel.get(),
        action=action,
        entity_type=entity._meta.db_table if entity is not None else "",
        entity_id=entity.pk if entity is not None else None,
        before=_plain(before),
        after=_plain(after),
        reason=reason,
        request_id=context.request_id.get(),
    )

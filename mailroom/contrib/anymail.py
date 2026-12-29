"""Explicitly attach to authenticated Anymail tracking signals in AppConfig.ready."""

from uuid import UUID
from anymail.signals import tracking
from mailroom.feedback import _record
from mailroom.preferences import validate


def connect(resolve, *, uid="mailroom.anymail"):
    """resolve(sender,event,esp_name) must verify the source account and correlation."""

    def receive(sender, event, esp_name=None, **kwargs):
        kind = {
            "sent": "accepted",
            "delivered": "delivered",
            "complained": "complaint",
            "bounced": "hard_bounce",
            "deferred": "soft_bounce",
        }.get(event.event_type)
        if not kind or not event.event_id:
            return
        scope = resolve(sender, event, esp_name)
        if scope is None:
            return
        tenant, account, token = scope
        validate(tenant, account, event.event_id)
        _record(tenant, account, event.event_id, UUID(str(token)), kind)

    tracking.connect(receive, weak=False, dispatch_uid=uid)

"""Opt-in sequential streams and terminal failure review."""

from django.db import transaction

from .models import Delivery, Quarantine, RevisionHead
from .planner import Route, enqueue
from .preferences import validate


class RevisionBlocked(Exception):
    """Keep the next revision with the producer until the current one is accepted."""


@transaction.atomic
def enqueue_revision(*, tenant, stream, revision, route):
    validate(tenant, stream, route.account)
    if (
        type(revision) is not int
        or not 1 <= revision <= 2**63 - 1
        or type(route) is not Route
    ):
        raise ValueError("Expected a positive revision and a machine route")
    head, _ = RevisionHead.objects.select_for_update().get_or_create(
        tenant=tenant, account=route.account, stream=stream
    )
    if revision not in (head.revision, head.revision + 1):
        raise RevisionBlocked("Stale revision or gap")
    if revision > head.revision and head.latest_id and head.latest.state != "accepted":
        raise RevisionBlocked("Prior revision has no acceptance")
    import hashlib
    import json

    identity = hashlib.sha256(
        json.dumps([route.account, stream, revision]).encode()
    ).hexdigest()
    plan = enqueue(
        tenant=tenant,
        source="mailroom.revision",
        event_id=identity,
        event={
            "rule": route.rule,
            "operation": route.operation,
            "target": route.target,
            "payload": route.payload,
            "start": route.not_before.isoformat() if route.not_before else None,
            "end": route.expires_at.isoformat() if route.expires_at else None,
        },
        routes=lambda: [route],
    )
    job = plan.deliveries.get(account=route.account)
    if revision > head.revision:
        head.latest = job
        head.revision = revision
        head.save(update_fields=["latest", "revision"])
    return job


@transaction.atomic
def quarantine(*, tenant, delivery_id, actor, reference):
    validate(tenant, actor, reference)
    job = Delivery.objects.select_for_update(of=("self",)).get(
        pk=delivery_id, plan__tenant=tenant, state="failed"
    )
    item, created = Quarantine.objects.get_or_create(
        delivery=job, defaults={"actor": actor, "reference": reference}
    )
    if not created and (item.actor, item.reference) != (actor, reference):
        raise ValueError("Existing quarantine record differs")
    return item


def poison_queue(tenant):
    validate(tenant)
    return (
        Delivery.objects.filter(
            plan__tenant=tenant, state="failed", quarantine__isnull=True
        )
        .order_by("due", "pk")
        .values("pk", "account", "attempts", "due")
    )

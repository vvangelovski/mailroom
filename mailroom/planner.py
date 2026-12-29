"""Persist routing decisions in the caller's default database transaction."""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from .scheduling import schedule

from django.db import transaction
from .models import Plan, Delivery
from .preferences import check, validate


@dataclass(frozen=True)
class Route:
    rule: str
    account: str
    operation: str
    target: str
    payload: dict
    not_before: datetime | None = field(default=None, kw_only=True)
    expires_at: datetime | None = field(default=None, kw_only=True)


@dataclass(frozen=True, kw_only=True)
class Notification(Route):
    channel: str
    topic: str
    default_enabled: bool = False


@transaction.atomic
def enqueue(*, tenant, source, event_id, event, routes):
    validate(tenant, source, event_id)
    encoded = json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False)
    fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
    plan, new = Plan.objects.get_or_create(
        tenant=tenant,
        source=source,
        event_id=event_id,
        defaults={"fingerprint": fingerprint},
    )
    if plan.fingerprint != fingerprint:
        raise ValueError("Conflicting event for existing identity")
    if new:
        jobs = []
        for route in routes():
            validate(route.rule, route.account, route.operation, route.target)
            if not isinstance(route.payload, dict):
                raise ValueError("Expected a JSON object")
            json.dumps(route.payload, allow_nan=False)
            job = Delivery(
                plan=plan,
                rule=route.rule,
                account=route.account,
                operation=route.operation,
                target=route.target,
                payload=route.payload,
            )
            schedule(job, route.not_before, route.expires_at)
            if isinstance(route, Notification):
                validate(route.channel, route.topic)
                job.channel = route.channel
                job.topic = route.topic
                job.default_enabled = route.default_enabled
                if job.state != "expired":
                    job.suppression = check(job)
                if job.suppression:
                    job.state = "suppressed"
                    job.payload = {}
            jobs.append(job)
        Delivery.objects.bulk_create(jobs)
    return plan


def ledger_sender(resolve):
    from dataclasses import asdict

    def receive(event):
        enqueue(
            tenant=event.tenant,
            source="ledgerroom",
            event_id=event.event_id,
            event=asdict(event),
            routes=lambda: resolve(event),
        )

    return receive

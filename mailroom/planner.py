"""Persist routing decisions in the caller's default database transaction."""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime

from django.db import transaction

from .models import Delivery, Plan
from .preferences import check, validate
from .scheduling import schedule
from .storage import plan_once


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


def fingerprint_of(event):
    encoded = json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


@transaction.atomic
def enqueue(*, tenant, source, event_id, event, routes):
    validate(tenant, source, event_id)
    fingerprint = fingerprint_of(event)
    plan, new = plan_once(tenant, source, event_id, fingerprint)
    if plan.fingerprint != fingerprint:
        raise ValueError("Conflicting event for existing identity")
    if new:
        Delivery.objects.bulk_create(_jobs(plan, routes()))
    return plan


def _jobs(plan, routes):
    jobs = []
    for route in routes:
        validate(route.rule, route.account, route.operation, route.target)
        if not isinstance(route.payload, dict):
            raise ValueError("Expected a JSON object")  # noqa: TRY004 - v1 exception contract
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
    return jobs


@transaction.atomic
def enqueue_many(*, tenant, source, events):
    """One bounded group of (event_id, JSON event, lazy routes) triples."""
    from django.db import IntegrityError, connection

    validate(tenant, source)
    if not isinstance(events, (list, tuple)) or not 1 <= len(events) <= 500:
        raise ValueError("Expected 1–500 events")
    unique = {}
    for identity, event, routes in events:
        validate(identity)
        fingerprint = fingerprint_of(event)
        if identity in unique and unique[identity][0] != fingerprint:
            raise ValueError("Conflicting batch identity")
        unique.setdefault(identity, (fingerprint, routes))

    def sequential():
        return [
            enqueue(tenant=tenant, source=source, event_id=i, event=e, routes=r)
            for i, e, r in events
        ]

    if not connection.features.can_return_rows_from_bulk_insert:
        return sequential()
    existing = {
        p.event_id: p
        for p in Plan.objects.filter(tenant=tenant, source=source, event_id__in=unique)
    }
    for i, p in existing.items():
        if p.fingerprint != unique[i][0]:
            raise ValueError("Conflicting stored identity")
    fresh = [
        Plan(tenant=tenant, source=source, event_id=i, fingerprint=unique[i][0])
        for i in sorted(unique.keys() - existing.keys())
    ]
    try:
        with transaction.atomic():
            Plan.objects.bulk_create(fresh)
    except IntegrityError:
        # A concurrent producer won. No route factory has run yet.
        return sequential()
    jobs = []
    for plan in fresh:
        existing[plan.event_id] = plan
        jobs.extend(_jobs(plan, unique[plan.event_id][1]()))
    Delivery.objects.bulk_create(jobs)
    return [existing[i] for i, _, _ in events]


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

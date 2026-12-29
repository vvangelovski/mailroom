"""Persist routing decisions in the caller's default database transaction."""

import hashlib
import json
from dataclasses import dataclass

from django.db import transaction
from .models import Plan, Delivery


@dataclass(frozen=True)
class Route:
    rule: str
    account: str
    operation: str
    target: str
    payload: dict


def validate(*values):
    if any(
        not isinstance(v, str) or not v.strip() or len(v) > 128 or "\0" in v
        for v in values
    ):
        raise ValueError("Identifiers must be nonblank strings up to 128 characters")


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
            jobs.append(
                Delivery(
                    plan=plan,
                    rule=route.rule,
                    account=route.account,
                    operation=route.operation,
                    target=route.target,
                    payload=route.payload,
                )
            )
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

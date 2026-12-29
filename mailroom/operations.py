"""Tenant-scoped operations. Callers must authorize the operator."""

from datetime import timedelta
from uuid import UUID

from django.db import transaction
from django.db.models import Count, Min
from django.utils import timezone

from .destinations import destination
from .models import Attempt, Delivery
from .preferences import validate
from .sdk import Adapter
from .worker import reconcile


def metrics(tenant, age=3600):
    validate(tenant)
    if age < 0:
        raise ValueError("Expected nonnegative age")
    now = timezone.now()
    rows = Delivery.objects.filter(plan__tenant=tenant)
    held = Attempt.objects.filter(delivery__plan__tenant=tenant, outcome="unknown")
    oldest = held.aggregate(old=Min("finished"))["old"]
    return dict(
        states=dict(
            rows.values("state").annotate(n=Count("pk")).values_list("state", "n")
        ),
        overdue=held.filter(finished__lte=now - timedelta(seconds=age)).count(),
        oldest_seconds=max(0, int((now - oldest).total_seconds())) if oldest else None,
    )


def observe(tenant, *, apply=False, limit=100, after=0):
    validate(tenant)
    if (
        not 1 <= limit <= 1000
        or after < 0
        or transaction.get_connection().in_atomic_block
    ):
        raise ValueError("Run bounded probes outside transactions")
    rows = (
        Attempt.objects.filter(
            pk__gt=after,
            delivery__plan__tenant=tenant,
            delivery__state="unknown",
            outcome="unknown",
        )
        .select_related("delivery__plan")
        .order_by("pk")
    )
    for attempt in rows[:limit]:
        job = attempt.delivery
        job.lease = attempt.token
        try:
            adapter = destination(job)
            reference = (
                adapter.receipt(job) if isinstance(adapter, Adapter) else NotImplemented
            )
            if reference is NotImplemented:
                probe = getattr(adapter, "observed", None)
                status = "unsupported"
                if probe:
                    status = "confirmed" if probe(job) is True else "held"
                reference = f"observed:{attempt.token}"
            else:
                status = "confirmed" if reference else "held"
        except Exception:
            status = "unavailable"
        if status == "confirmed" and apply:
            try:
                reconcile(
                    tenant=tenant,
                    token=attempt.token,
                    accepted=True,
                    actor="mailroom.observe",
                    reference=reference,
                )
            except (Attempt.DoesNotExist, Delivery.DoesNotExist):
                status = "changed"
        yield dict(id=attempt.pk, token=str(attempt.token), status=status)


@transaction.atomic
def decisions(tenant, items, *, actor, apply=False):
    validate(tenant, actor)
    if not isinstance(items, list) or not 1 <= len(items) <= 1000:
        raise ValueError("Expected 1 to 1000 decisions")
    prepared = {}
    for item in items:
        if (
            not isinstance(item, dict)
            or set(item) != {"token", "accepted", "reference"}
            or type(item["accepted"]) is not bool
        ):
            raise ValueError("Invalid decision")
        validate(item["reference"], item["token"])
        token = UUID(item["token"])
        if token in prepared:
            raise ValueError("Duplicate token")
        prepared[token] = item
    for token, item in sorted(prepared.items()):
        if apply:
            reconcile(tenant=tenant, actor=actor, **item)
        else:
            Attempt.objects.get(
                token=token,
                delivery__plan__tenant=tenant,
                outcome="unknown",
                delivery__state="unknown",
                resolution="",
            )
    return len(items)


def redact(tenant, *, days, apply=False):
    validate(tenant)
    if not 1 <= days <= 36500:
        raise ValueError("Expected positive retention days")
    cutoff = timezone.now() - timedelta(days=days)
    rows = (
        Delivery.objects.filter(
            plan__tenant=tenant, state__in=["accepted", "failed"], due__lte=cutoff
        )
        .exclude(payload={})
        .exclude(attempt__resolved_at__gt=cutoff)
    )
    return rows.update(payload={}) if apply else rows.count()

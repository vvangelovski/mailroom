"""Single worker on SQLite. Concurrent workers require PostgreSQL."""

from datetime import timedelta
from uuid import uuid4

from django.db import connection, transaction
from django.utils import timezone

from .models import Attempt, Delivery
from .planner import validate

MAX_ATTEMPTS = 5


class Retryable(Exception):
    """Only raise when the destination definitely rejected the operation."""


@transaction.atomic
def _claim():
    now = timezone.now()
    job = (
        Delivery.objects.filter(state__in=["ready", "retry"], due__lte=now)
        .order_by("due", "pk")
        .select_for_update(
            skip_locked=connection.features.has_select_for_update_skip_locked
        )
        .first()
    )
    if job is None:
        return None
    job.state = "sending"
    job.lease = uuid4()
    job.attempts += 1
    job.due = now + timedelta(seconds=60)
    job.save()
    Attempt.objects.create(delivery=job, token=job.lease)
    return job


@transaction.atomic
def _finish(job, state):
    now = timezone.now()
    due = (
        now + timedelta(seconds=5 * 2 ** (job.attempts - 1))
        if state == "retry"
        else now
    )
    changed = Delivery.objects.filter(
        pk=job.pk, state="sending", lease=job.lease
    ).update(state=state, lease=None, due=due)
    if not changed:
        return "lost"
    Attempt.objects.filter(token=job.lease).update(outcome=state, finished=now)
    return state


def expire():
    return sum(
        _finish(job, "unknown") == "unknown"
        for job in Delivery.objects.filter(
            state="sending", due__lte=timezone.now()
        ).iterator()
    )


def work(send, limit=100):
    if connection.in_atomic_block or not connection.get_autocommit():
        raise RuntimeError("Run workers outside transactions")
    if limit < 1:
        raise ValueError("Expected positive limit")
    counts = {"expired": expire()}
    for _ in range(limit):
        job = _claim()
        if job is None:
            break
        try:
            send(job)
        except Retryable:
            state = "retry" if job.attempts < MAX_ATTEMPTS else "failed"
        except Exception:
            state = "unknown"
        else:
            state = "accepted"
        result = _finish(job, state)
        counts[result] = counts.get(result, 0) + 1
    return counts


@transaction.atomic
def reconcile(*, tenant, token, accepted, reference):
    validate(tenant, reference)
    if type(accepted) is not bool:
        raise ValueError("Expected a verified boolean decision")
    attempt = Attempt.objects.select_for_update().get(
        token=token, delivery__plan__tenant=tenant, outcome="unknown", resolution=""
    )
    job = Delivery.objects.select_for_update().get(
        pk=attempt.delivery_id, state="unknown"
    )
    job.state = (
        "accepted"
        if accepted
        else ("retry" if job.attempts < MAX_ATTEMPTS else "failed")
    )
    job.save(update_fields=["state"])
    attempt.resolution = reference
    attempt.outcome = "confirmed" if accepted else "rejected"
    attempt.save(update_fields=["resolution", "outcome"])

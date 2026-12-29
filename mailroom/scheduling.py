"""Scheduling applies before claim. Authorize actors in the calling application."""

from datetime import datetime, timezone as tz
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from .models import Delivery
from .preferences import validate


def schedule(job, start, end):
    for value in (start, end):
        if value is not None and (
            not settings.USE_TZ
            or not isinstance(value, datetime)
            or timezone.is_naive(value)
        ):
            raise ValueError("Scheduling requires USE_TZ and aware datetimes")
    start = start.astimezone(tz.utc) if start else None
    end = end.astimezone(tz.utc) if end else None
    if start is not None and end is not None and start >= end:
        raise ValueError("Empty delivery window")
    job.not_before = start
    job.expires_at = end
    if start is not None:
        job.due = max(job.due, start)
    if end is not None and end <= timezone.now():
        job.state = "expired"
        job.payload = {}


def overdue(job, now):
    return job.expires_at is not None and job.expires_at <= now


def expire_pending(job):
    job.state = "expired"
    job.payload = {}
    job.save(update_fields=["state", "payload"])
    return job


@transaction.atomic
def cancel(*, tenant, delivery_id, actor, reference):
    validate(tenant, actor, reference)
    job = Delivery.objects.select_for_update().get(pk=delivery_id, plan__tenant=tenant)
    if job.state == "cancelled":
        return True
    if job.state not in ("ready", "retry"):
        return False
    now = timezone.now()
    if overdue(job, now):
        expire_pending(job)
        return False
    job.state = "cancelled"
    job.cancelled_at = now
    job.cancelled_by = actor
    job.cancellation_reference = reference
    job.payload = {}
    job.save(
        update_fields=[
            "state",
            "cancelled_at",
            "cancelled_by",
            "cancellation_reference",
            "payload",
        ]
    )
    return True

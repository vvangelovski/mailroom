"""Single worker on SQLite. Concurrent workers require PostgreSQL."""

from datetime import timedelta
from uuid import uuid4

from django.db import connection, transaction
from django.utils import timezone

from django.db.models import Exists, OuterRef, Q
from .models import Attempt, Delivery, Window
from .destinations import dispatch, policy, Retryable, Rejected, Policy
from .scheduling import overdue, expire_pending
from .preferences import check, validate


@transaction.atomic
def _claim(registered=False):
    now = timezone.now()
    candidates = Delivery.objects.filter(state__in=["ready", "retry"])
    eligible = Q(due__lte=now) & (Q(not_before=None) | Q(not_before__lte=now))
    if registered:
        busy = Window.objects.filter(
            tenant=OuterRef("plan__tenant"), account=OuterRef("account")
        ).filter(Q(owner__isnull=False) | Q(available__gt=now))
        eligible &= ~Exists(busy)
    candidates = candidates.filter(eligible | Q(expires_at__lte=now))
    job = (
        candidates.order_by("due", "pk")
        .select_for_update(
            skip_locked=connection.features.has_select_for_update_skip_locked
        )
        .first()
    )
    if job is None:
        return None
    if overdue(job, timezone.now()):
        return expire_pending(job)
    reason = check(job)
    if reason:
        job.state = "suppressed"
        job.suppression = reason
        job.payload = {}
        job.save(update_fields=["state", "suppression", "payload"])
        return job
    job.state = "sending"
    job.lease = uuid4()
    if registered:
        window, _ = Window.objects.select_for_update().get_or_create(
            tenant=job.plan.tenant, account=job.account, defaults={"available": now}
        )
        if window.owner or window.available > now:
            return None
        if overdue(job, timezone.now()):
            return expire_pending(job)
        window.owner = job.lease
        options = policy(job)
        window.available = now + timedelta(seconds=options.spacing)
        if options.quota:
            period = timedelta(seconds=options.period)
            if window.period_start is None or now >= window.period_start + period:
                window.period_start = now
                window.used = 0
            window.used += 1
            if window.used >= options.quota:
                window.available = max(window.available, window.period_start + period)
        window.save()
    job.attempts += 1
    job.due = now + timedelta(seconds=60)
    job.save()
    Attempt.objects.create(delivery=job, token=job.lease)
    return job


@transaction.atomic
def _finish(job, state, diagnostic="", delay=0):
    now = timezone.now()
    # Serialize with authenticated callbacks before releasing the lease.
    early = None
    if job.channel == "email":
        attempt = Attempt.objects.select_for_update().get(token=job.lease)
        early = attempt.feedback.filter(kind="delivered").first()
        if early:
            state, diagnostic = "accepted", "early_feedback"
    due = now + timedelta(seconds=delay) if state == "retry" else now
    changed = Delivery.objects.filter(
        pk=job.pk, state="sending", lease=job.lease
    ).update(state=state, lease=None, due=due)
    if not changed:
        return "lost"
    window = Window.objects.select_for_update().filter(owner=job.lease).first()
    if window:
        if diagnostic == "throttled":
            window.available = max(window.available, now + timedelta(seconds=delay))
        if diagnostic in ("retryable", "throttled", "unconfirmed", "lease_expired"):
            options = policy(job)
            if options.failure_limit:
                window.failures = min(window.failures + 1, options.failure_limit)
                if window.failures >= options.failure_limit:
                    window.available = max(
                        window.available, now + timedelta(seconds=options.cooldown)
                    )
        else:
            window.failures = 0
        window.owner = None
        window.save()
    evidence = {}
    if early:
        evidence = {
            "resolution": f"feedback:{early.pk}",
            "resolved_by": "mailroom.feedback",
            "resolved_at": now,
        }
    Attempt.objects.filter(token=job.lease).update(
        outcome=state, finished=now, diagnostic=diagnostic, **evidence
    )
    return state


def expire():
    return sum(
        _finish(job, "unknown", "lease_expired") != "lost"
        for job in Delivery.objects.filter(
            state="sending", due__lte=timezone.now()
        ).iterator()
    )


def work(send=dispatch, limit=100, *, stopped=None):
    if connection.in_atomic_block or not connection.get_autocommit():
        raise RuntimeError("Run workers outside transactions")
    if limit < 1:
        raise ValueError("Expected positive limit")
    counts = {"expired": expire()}
    for _ in range(limit):
        if stopped and stopped():
            break
        job = _claim(send is dispatch)
        if job is None:
            break
        if job.state in ("suppressed", "expired"):
            label = "deadline_expired" if job.state == "expired" else "suppressed"
            counts[label] = counts.get(label, 0) + 1
            continue
        options = policy(job) if send is dispatch else Policy()
        diagnostic = ""
        delay = 0
        try:
            outcome = send(job)
        except Retryable as exc:
            state = "retry" if job.attempts < options.attempts else "failed"
            delay = max(options.backoff * 2 ** (job.attempts - 1), exc.after)
            diagnostic = "throttled" if exc.after else "retryable"
        except Rejected:
            state = "failed"
            diagnostic = "rejected"
        except Exception:
            state = "unknown"
            diagnostic = "unconfirmed"
        else:
            state = "accepted"
            if send is dispatch and outcome == "observed":
                diagnostic = "observed"
        result = _finish(job, state, diagnostic, delay)
        counts[result] = counts.get(result, 0) + 1
    return counts


@transaction.atomic
def reconcile(*, tenant, token, accepted, reference, actor=None):
    validate(tenant, reference)
    if actor is not None:
        validate(actor)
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
        else ("retry" if job.attempts < policy(job).attempts else "failed")
    )
    if job.state == "retry" and overdue(job, timezone.now()):
        expire_pending(job)
    else:
        job.save(update_fields=["state"])
    attempt.resolution = reference
    attempt.outcome = "confirmed" if accepted else "rejected"
    attempt.resolved_by = actor or ""
    attempt.resolved_at = timezone.now()
    attempt.save(update_fields=["resolution", "outcome", "resolved_by", "resolved_at"])

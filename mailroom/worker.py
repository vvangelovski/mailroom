"""Single worker on SQLite. Concurrent workers require PostgreSQL."""

from collections import deque
from datetime import timedelta
from time import monotonic
from uuid import uuid4

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from .destinations import Policy, Rejected, Retryable, dispatch, policy
from .models import Attempt, Delivery, Window
from .preferences import check, validate
from .scheduling import expire_pending, overdue
from .storage import accept, reserve, sqlite_candidate
from .telemetry import emit


@transaction.atomic
def _claim(registered=False, *, tenant=None, delivery_id=None):
    now = timezone.now()
    if connection.vendor == "sqlite":
        job = sqlite_candidate(now, registered, tenant, delivery_id)
    else:
        candidates = Delivery.objects.all()
        if tenant is not None:
            candidates = candidates.filter(plan__tenant=tenant)
        if delivery_id is not None:
            candidates = candidates.filter(pk=delivery_id)
        eligible = Q(due__lte=now) & (Q(not_before=None) | Q(not_before__lte=now))
        if registered and delivery_id is None:
            busy = Window.objects.filter(
                tenant=OuterRef("plan__tenant"), account=OuterRef("account")
            ).filter(Q(owner__isnull=False) | Q(available__gt=now))
            eligible &= ~Exists(busy)
        candidates = candidates.filter(eligible | Q(expires_at__lte=now))
        candidates = candidates.select_related("plan").order_by("due", "pk")
        job = (
            candidates.filter(state__in=["ready", "retry"])
            .select_for_update(
                skip_locked=connection.features.has_select_for_update_skip_locked,
                of=("self",) if connection.features.has_select_for_update_of else (),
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
        options = policy(job)
        # Atomic compare-and-set on a warm account. Deadlines and quotas
        # require rechecking the clock or counters after taking the lock.
        reserved = None
        if job.expires_at is None and not options.quota:
            reserved = reserve(job, now, now + timedelta(seconds=options.spacing))
            if reserved is False:
                return None
        if reserved is None:
            window, _ = Window.objects.select_for_update().get_or_create(
                tenant=job.plan.tenant, account=job.account, defaults={"available": now}
            )
            if window.owner or window.available > now:
                return None
            if overdue(job, timezone.now()):
                return expire_pending(job)
            window.owner = job.lease
            window.available = now + timedelta(seconds=options.spacing)
            if options.quota:
                period = timedelta(seconds=options.period)
                if window.period_start is None or now >= window.period_start + period:
                    window.period_start = now
                    window.used = 0
                window.used += 1
                if window.used >= options.quota:
                    window.available = max(
                        window.available, window.period_start + period
                    )
            window.save()
    job._registered = registered
    job.attempts += 1
    job.due = now + timedelta(seconds=60)
    job.save(update_fields=["state", "lease", "attempts", "due"])
    Attempt.objects.create(delivery=job, token=job.lease)
    return job


@transaction.atomic
def _finish(job, state, diagnostic="", delay=0):
    now = timezone.now()
    if (
        state == "accepted"
        and not diagnostic
        and not job.channel
        and getattr(job, "_registered", False)
        and connection.vendor in ("sqlite", "postgresql")
    ):
        return accept(job, now)
    # Serialize with authenticated callbacks before releasing the lease.
    early = None
    if job.channel == "email":
        attempt = Attempt.objects.select_for_update().get(token=job.lease)
        early = attempt.feedback.filter(kind__in=["accepted", "delivered"]).first()
        if early:
            state, diagnostic = "accepted", "early_feedback"
    due = now + timedelta(seconds=delay) if state == "retry" else now
    changed = Delivery.objects.filter(
        pk=job.pk, state="sending", lease=job.lease
    ).update(state=state, lease=None, due=due)
    if not changed:
        return "lost"
    window = None
    if getattr(job, "_registered", True):
        if state == "accepted":
            Window.objects.filter(owner=job.lease).update(owner=None, failures=0)
        else:
            window = Window.objects.select_for_update().filter(owner=job.lease).first()
    if window:
        if diagnostic == "throttled":
            window.available = max(window.available, now + timedelta(seconds=delay))
        if diagnostic in ("retryable", "throttled", "unconfirmed", "lease_expired"):
            options = policy(job)
            if options.adaptive_max or options.failure_limit:
                window.failures = min(
                    window.failures + 1,
                    max(options.failure_limit, 20 if options.adaptive_max else 0),
                )
                if options.adaptive_max and diagnostic in ("throttled", "retryable"):
                    penalty = min(
                        options.adaptive_max,
                        options.backoff * 2 ** (min(window.failures, 20) - 1),
                    )
                    window.available = max(
                        window.available, now + timedelta(seconds=penalty)
                    )
                if options.failure_limit and window.failures >= options.failure_limit:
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


def work(
    send=dispatch, limit=100, *, stopped=None, fair=False, delivery_id=None, tenant=None
):
    if connection.in_atomic_block or not connection.get_autocommit():
        raise RuntimeError("Run workers outside transactions")
    if limit < 1:
        raise ValueError("Expected positive limit")
    targeted = delivery_id is not None
    if targeted:
        validate(tenant)
        if type(delivery_id) is not int or delivery_id < 1 or fair:
            raise ValueError("Expected one positive delivery ID without fair rotation")
        limit = 1
    elif tenant is not None:
        raise ValueError("A targeted wake-up requires a delivery ID")
    if getattr(settings, "MAILROOM_PAUSED", False) is not False:
        return {"paused": 1}
    # A targeted wake-up never sweeps unrelated leases. Keep a regular worker running.
    counts = {"expired": 0 if targeted else expire()}
    rotation = None
    if fair:
        rotation = deque(
            Delivery.objects.filter(state__in=["ready", "retry"])
            .values_list("plan__tenant", flat=True)
            .order_by("plan__tenant")
            .distinct()
        )
        # A limit of one must not always prefer the first tenant on restart.
        previous = (
            Attempt.objects.order_by("-pk")
            .values_list("delivery__plan__tenant", flat=True)
            .first()
        )
        if previous in rotation:
            rotation.rotate(-rotation.index(previous) - 1)
    for _ in range(limit):
        if stopped and stopped():
            break
        if targeted:
            job = _claim(send is dispatch, tenant=tenant, delivery_id=delivery_id)
        elif rotation is None:
            job = _claim(send is dispatch)
        else:
            while rotation:
                tenant = rotation.popleft()
                job = _claim(send is dispatch, tenant=tenant)
                if job is not None:
                    rotation.append(tenant)
                    break
            else:
                break
        if job is None:
            break
        if job.state in ("suppressed", "expired"):
            label = "deadline_expired" if job.state == "expired" else "suppressed"
            counts[label] = counts.get(label, 0) + 1
            continue
        options = policy(job) if send is dispatch else Policy()
        diagnostic = ""
        delay = 0
        started = monotonic()
        try:
            outcome = send(job)
        except Retryable as exc:
            state = "retry" if job.attempts < options.attempts else "failed"
            delay = max(options.backoff * 2 ** (job.attempts - 1), exc.after)
            diagnostic = "throttled" if exc.after else "retryable"
        except Rejected:
            state = "failed"
            diagnostic = "rejected"
        except Exception:  # noqa: BLE001 - hold ambiguous provider failures
            state = "unknown"
            diagnostic = "unconfirmed"
        else:
            state = "accepted"
            if send is dispatch and outcome == "observed":
                diagnostic = "observed"
        result = _finish(job, state, diagnostic, delay)
        emit(result, started)
        counts[result] = counts.get(result, 0) + 1
    return counts


@transaction.atomic
def reconcile(
    *,
    tenant,
    token,
    accepted,
    reference,
    actor=None,
    justification=None,
    decision_batch=None,
):
    validate(tenant, reference)
    if justification is not None:
        validate(justification)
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
    attempt.justification = justification or ""
    attempt.decision_batch = decision_batch
    attempt.resolution = reference
    attempt.outcome = "confirmed" if accepted else "rejected"
    attempt.resolved_by = actor or ""
    attempt.resolved_at = timezone.now()
    attempt.save(
        update_fields=[
            "resolution",
            "outcome",
            "resolved_by",
            "resolved_at",
            "justification",
            "decision_batch",
        ]
    )

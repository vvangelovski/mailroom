"""One native request for one unpaced machine destination."""

from collections import Counter, defaultdict
from datetime import timedelta
from time import monotonic
from uuid import uuid4

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from .capabilities import describe
from .destinations import Rejected, Retryable, policy, resolve
from .models import Attempt, Delivery, Window
from .scheduling import expire_pending, overdue
from .sdk import Message
from .telemetry import emit
from .worker import expire


@transaction.atomic
def _claim(tenant, account, size, counts):
    now = timezone.now()
    jobs = list(
        Delivery.objects.filter(
            plan__tenant=tenant,
            account=account,
            channel="",
            topic="",
            state__in=["ready", "retry"],
        )
        .filter(
            Q(expires_at__lte=now)
            | (Q(due__lte=now) & (Q(not_before=None) | Q(not_before__lte=now)))
        )
        .select_related("plan")
        .select_for_update(
            skip_locked=connection.features.has_select_for_update_skip_locked,
            of=("self",) if connection.features.has_select_for_update_of else (),
        )
        .order_by("due", "pk")[:size]
    )
    if not jobs:
        return [], None
    options = policy(jobs[0])
    if (
        options.spacing
        or options.quota
        or options.failure_limit
        or options.adaptive_max
    ):
        raise ValueError("Use work() for paced or circuit-protected accounts")
    window, _ = Window.objects.select_for_update().get_or_create(
        tenant=tenant, account=account, defaults={"available": now}
    )
    now = timezone.now()
    if window.owner or window.available > now:
        return [], None
    active = []
    for job in jobs:
        if overdue(job, now):
            expire_pending(job)
            counts["deadline_expired"] += 1
            continue
        job.lease = uuid4()
        job.attempts += 1
        job.state = "sending"
        job.due = now + timedelta(seconds=60)
        active.append(job)
    if active:
        window.owner = active[0].lease
        window.save(update_fields=["owner"])
        Delivery.objects.bulk_update(active, ["lease", "attempts", "state", "due"])
        Attempt.objects.bulk_create(
            [Attempt(delivery=j, token=j.lease) for j in active]
        )
    return active, options


@transaction.atomic
def _finish(jobs, results, options):
    locked = dict(
        Delivery.objects.select_for_update()
        .filter(pk__in=[j.pk for j in jobs], state="sending")
        .order_by("pk")
        .values_list("pk", "lease")
    )
    now = timezone.now()
    groups = defaultdict(list)
    outcomes = []
    throttle = 0
    for job, result in zip(jobs, results, strict=True):
        if locked.get(job.pk) != job.lease:
            outcomes.append("lost")
            continue
        delay = 0
        if result is None:
            state, code = "accepted", ""
        elif isinstance(result, Retryable):
            state = "retry" if job.attempts < options.attempts else "failed"
            code = "throttled" if result.after else "retryable"
            throttle = max(throttle, result.after)
            if state == "retry":
                delay = max(options.backoff * 2 ** (job.attempts - 1), result.after)
        elif isinstance(result, Rejected):
            state, code = "failed", "rejected"
        else:
            state, code = "unknown", "unconfirmed"
        outcomes.append(state)
        groups[state, code, delay].append(job)
    for (state, code, delay), group in groups.items():
        Delivery.objects.filter(pk__in=[j.pk for j in group]).update(
            state=state, lease=None, due=now + timedelta(seconds=delay)
        )
        Attempt.objects.filter(token__in=[j.lease for j in group]).update(
            outcome=state, diagnostic=code, finished=now
        )
    Window.objects.filter(owner=jobs[0].lease).update(
        owner=None, failures=0, available=now + timedelta(seconds=throttle)
    )
    return outcomes


def work_batch(tenant, account, *, limit=10):
    if connection.in_atomic_block or not connection.get_autocommit():
        raise RuntimeError("Run workers outside transactions")
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("Expected 1–10 entries")
    if getattr(settings, "MAILROOM_PAUSED", False) is not False:
        return {"paused": 1}
    adapter = resolve(tenant, account)
    caps = describe(adapter)
    if (
        caps.batch_size < 2
        or caps.retry_owner != "mailroom"
        or not callable(getattr(adapter, "send_batch", None))
    ):
        raise ValueError("Native batch adapter required")
    counts = Counter(expired=expire())
    jobs, options = _claim(tenant, account, min(limit, caps.batch_size), counts)
    if jobs:
        started = monotonic()
        try:
            results = list(adapter.send_batch([Message.from_job(j) for j in jobs]))
            if len(results) != len(jobs):
                raise ValueError
        except Exception:  # noqa: BLE001 - no reliable per-entry evidence
            results = [False] * len(jobs)
        for state in _finish(jobs, results, options):
            emit(state, started, len(jobs))
            counts[state] += 1
    return dict(counts)

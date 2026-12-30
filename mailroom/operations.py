"""Tenant-scoped operations. Callers must authorize the operator."""

import time
from datetime import timedelta
from uuid import UUID, uuid4

from django.conf import settings
from django.db import transaction
from django.db.models import Avg, Count, F, Min, Q
from django.db.models.functions import Coalesce, Greatest
from django.utils import timezone

from .destinations import Rejected, Retryable, destination
from .models import Attempt, Delivery, Window
from .preferences import validate
from .sdk import Adapter
from .worker import reconcile


def incidents(tenant, *, age=None):
    """Group current actionable work by account without probing providers."""
    validate(tenant)
    configured = getattr(settings, "MAILROOM_ALERTS", {})
    if not isinstance(configured, dict):
        raise ValueError("Expected alert settings by tenant")  # noqa: TRY004 - v1 exception contract
    config = configured.get(tenant, {})
    limits = {"age": 3600, "holds": None, "backlog": None, "failures": None}
    if not isinstance(config, dict) or config.keys() - limits.keys():
        raise ValueError("Invalid alert settings")
    limits.update(config)
    if age is not None:
        limits["age"] = age
    for name, value in limits.items():
        if value is None and name != "age":
            continue
        if (
            type(value) is not int
            or not (0 if name == "age" else 1) <= value <= 31536000
        ):
            raise ValueError("Invalid alert threshold")
    now = timezone.now()
    due = Q(state__in=["ready", "retry"], due__lte=now) & (
        Q(not_before=None) | Q(not_before__lte=now)
    )
    rows = (
        Delivery.objects.filter(plan__tenant=tenant)
        .values("account")
        .annotate(
            total=Count("pk"),
            **{
                name: Count("pk", filter=Q(state=name))
                for name in (
                    "failed",
                    "accepted",
                    "retry",
                    "expired",
                    "cancelled",
                    "suppressed",
                )
            },
            backlog=Count("pk", filter=due),
            first_due=Min(Greatest("due", Coalesce("not_before", "due")), filter=due),
            holds=Count("pk", filter=Q(state="unknown")),
        )
        .order_by("account")
    )
    held = {
        r["delivery__account"]: r
        for r in Attempt.objects.filter(
            delivery__plan__tenant=tenant, outcome="unknown"
        )
        .values("delivery__account")
        .annotate(
            oldest=Min("finished"),
            overdue=Count(
                "pk", filter=Q(finished__lte=now - timedelta(seconds=limits["age"]))
            ),
        )
    }
    windows = {w.account: w for w in Window.objects.filter(tenant=tenant)}
    results = []
    for row in rows:
        account = row["account"]
        window = windows.get(account)
        oldest = held.get(account, {}).get("oldest")
        first_due = row.pop("first_due")
        row.update(
            backlog_seconds=max(0, int((now - first_due).total_seconds()))
            if first_due
            else None,
            oldest_seconds=max(0, int((now - oldest).total_seconds()))
            if oldest
            else None,
            overdue=held.get(account, {}).get("overdue", 0),
            failures=window.failures if window else 0,
            cooldown_seconds=max(0, int((window.available - now).total_seconds()))
            if window
            else 0,
        )
        if window and window.owner:
            row["condition"] = "In use"
        elif window and window.available > now:
            row["condition"] = "Cooling down"
        elif row["holds"] or row["failed"]:
            row["condition"] = "Review"
        else:
            row["condition"] = "Available"
        alerts = ["overdue"] if row["overdue"] else []
        alerts.extend(
            name
            for name in ("holds", "backlog", "failures")
            if limits[name] and row[name] >= limits[name]
        )
        row["alerts"] = alerts
        results.append(row)
    return results


def metrics(tenant, age=None):
    validate(tenant)
    accounts = incidents(tenant, age=age)
    rows = Delivery.objects.filter(plan__tenant=tenant)
    resolved = Attempt.objects.filter(
        delivery__plan__tenant=tenant, resolved_at__isnull=False
    )
    summary = resolved.aggregate(
        automatic=Count(
            "pk", filter=Q(resolved_by__in=["mailroom.feedback", "mailroom.observe"])
        ),
        total=Count("pk"),
        latency=Avg(F("resolved_at") - F("finished")),
    )
    automatic = summary["automatic"]
    manual = summary["total"] - automatic
    count = rows.count()
    return {
        "deliveries": count,
        "automatic_resolutions": automatic,
        "operator_decisions": manual,
        "decisions_per_1000": round(manual * 1000 / count, 2) if count else None,
        "mean_resolution_ms": round(summary["latency"].total_seconds() * 1000)
        if summary["latency"] is not None
        else None,
        "states": dict(
            rows.values("state").annotate(n=Count("pk")).values_list("state", "n")
        ),
        "overdue": sum(r["overdue"] for r in accounts),
        "oldest_seconds": max(
            (r["oldest_seconds"] for r in accounts if r["oldest_seconds"] is not None),
            default=None,
        ),
        "accounts": accounts,
        "alerting_accounts": sum(bool(r["alerts"]) for r in accounts),
    }


def observe(tenant, *, apply=False, limit=100, after=0, max_wait=0):
    validate(tenant)
    if (
        not 1 <= limit <= 1000
        or after < 0
        or type(max_wait) is not int
        or not 0 <= max_wait <= 60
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
    blocked = {}
    for attempt in rows[:limit]:
        job = attempt.delivery
        job.lease = attempt.token
        delays = getattr(settings, "MAILROOM_OBSERVE_BACKOFF", {}).get(
            (tenant, job.account), ()
        )
        if (
            not isinstance(delays, (tuple, list))
            or len(delays) > 3
            or any(type(d) is not int or not 1 <= d <= 60 for d in delays)
        ):
            raise ValueError(
                "Expected up to three positive delays in seconds (maximum 60)"
            )
        probes = waited = hint = 0
        status = "throttled"
        if job.account in blocked:
            hint = blocked[job.account]
        else:
            while True:
                probes += 1
                hint = 0
                try:
                    adapter = destination(job)
                    reference = (
                        adapter.receipt(job)
                        if isinstance(adapter, Adapter)
                        else NotImplemented
                    )
                    if reference is NotImplemented:
                        probe = getattr(adapter, "observed", None)
                        status = "unsupported"
                        if probe:
                            status = "confirmed" if probe(job) is True else "held"
                        reference = f"observed:{attempt.token}"
                    else:
                        status = "confirmed" if reference else "held"
                except Retryable as exc:
                    hint = exc.after
                    status = "throttled" if hint else "unavailable"
                except Rejected:
                    status = "rejected"
                except Exception:  # noqa: BLE001 - unavailable evidence stays held
                    status = "unavailable"
                if status not in ("held", "unavailable", "throttled"):
                    break
                if probes > len(delays) or max(delays[probes - 1], hint) > max_wait:
                    if hint:
                        blocked[job.account] = hint
                    break
                pause = max(delays[probes - 1], hint)
                time.sleep(pause)
                max_wait -= pause
                waited += pause
                if not rows.filter(pk=attempt.pk).exists():
                    status = "changed"
                    break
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
        yield {
            "id": attempt.pk,
            "token": str(attempt.token),
            "account": job.account,
            "cause": attempt.diagnostic
            if attempt.diagnostic in ("lease_expired", "unconfirmed", "restore_gap")
            else "unknown",
            "status": status,
            "probes": probes,
            "wait_seconds": waited,
            "retry_after": hint,
        }


@transaction.atomic
def decisions(tenant, items, *, actor, apply=False, justification=None):
    validate(tenant, actor)
    if actor in ("mailroom.feedback", "mailroom.observe"):
        raise ValueError("Reserved operator identity")
    if justification is not None:
        validate(justification)
    batch = uuid4()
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
    if apply:
        for token, item in sorted(prepared.items()):
            reconcile(
                tenant=tenant,
                actor=actor,
                justification=justification,
                decision_batch=batch,
                **item,
            )
    else:
        tokens = list(prepared)
        for offset in range(0, len(tokens), 400):
            group = tokens[offset : offset + 400]
            found = Attempt.objects.filter(
                token__in=group,
                delivery__plan__tenant=tenant,
                outcome="unknown",
                delivery__state="unknown",
                resolution="",
            ).count()
            if found != len(group):
                raise Attempt.DoesNotExist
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

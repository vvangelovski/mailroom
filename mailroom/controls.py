"""Optional per-delivery controls. Use a versioned rule for each wire schema."""

from datetime import UTC, datetime, timedelta

from django.db.models import F

from .destinations import Rejected, Retryable
from .models import Plan, Spend
from .planner import _jobs
from .preferences import validate


def _units(value):
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ValueError("Expected nonnegative integer units")
    return value


def preview(*, tenant, source, event_id, routes, prices, renderers=None):
    """Evaluate local routing and preferences without inserting a plan."""
    validate(tenant, source, event_id)
    plan = Plan(tenant=tenant, source=source, event_id=event_id)
    result = []
    for job in _jobs(plan, routes()):
        render = (renderers or {}).get(job.account)
        result.append(
            {
                "rule": job.rule,
                "account": job.account,
                "target": job.target,
                "state": job.state,
                "reason": job.suppression,
                "due": job.due,
                "payload": job.payload,
                "rendered": render(job) if render and job.state == "ready" else None,
                "units": _units(prices[job.account]) if job.state == "ready" else 0,
            }
        )
    return result


class Controlled:
    """Choose one adapter before sending. Never fail over on transport exceptions."""

    def __init__(self, *, versions, daily_limit, units, available=None, standby=None):
        if (
            not isinstance(versions, dict)
            or not versions
            or (
                standby is not None
                and (
                    not isinstance(standby, dict)
                    or not standby.keys() <= versions.keys()
                )
            )
        ):
            raise ValueError("Expected a version mapping and matching standby rules")
        if available is not None and not callable(available):
            raise TypeError("Expected an availability check")
        for rule, adapter in [*versions.items(), *(standby or {}).items()]:
            validate(rule)
            if not callable(getattr(adapter, "send", None)):
                raise TypeError("Expected an adapter")
        self.versions = versions
        self.limit = _units(daily_limit)
        self.units = _units(units)
        self.available = available
        self.standby = standby

    def send(self, job, key):
        adapter = self.versions.get(job.rule)
        if adapter is None or self.units > self.limit:
            raise Rejected()
        availability = self.available(job) if self.available is not None else True
        if availability is not True and availability is not False:
            raise Retryable(after=60)
        if availability is False:
            if job.attempts != 1 or not self.standby or job.rule not in self.standby:
                raise Retryable(after=60)
            adapter = self.standby[job.rule]
        if self.units:
            now = datetime.now(UTC)
            day = now.date()
            row, _ = Spend.objects.get_or_create(
                tenant=job.plan.tenant, account=job.account, day=day
            )
            if not Spend.objects.filter(
                pk=row.pk, units__lte=self.limit - self.units
            ).update(units=F("units") + self.units):
                midnight = now.replace(
                    hour=0, minute=0, second=0, microsecond=0
                ) + timedelta(days=1)
                raise Retryable(after=int((midnight - now).total_seconds()) + 1)
        return adapter.send(job, key)


def timeline(*, tenant, source, event_id):
    plan = Plan.objects.get(tenant=tenant, source=source, event_id=event_id)
    events = [(plan.created, "planned", None, None)]
    for job in plan.deliveries.prefetch_related("attempt_set__feedback").order_by("pk"):
        for attempt in job.attempt_set.all():
            events.append((attempt.started, "started", job.pk, job.account))
            if attempt.finished:
                events.append(
                    (
                        attempt.finished,
                        "unknown" if attempt.resolved_at else attempt.outcome,
                        job.pk,
                        job.account,
                    )
                )
            if attempt.resolved_at:
                events.append(
                    (attempt.resolved_at, attempt.outcome, job.pk, job.account)
                )
            for feedback in attempt.feedback.all():
                events.append((feedback.received, feedback.kind, job.pk, job.account))
    return sorted(events, key=lambda event: event[0])


def maintain(tenant, *, retention_days, apply=False, after=0, limit=100):
    """One scheduled pass. Never authorize a retry on missing evidence."""
    from .operations import observe, redact

    _units(retention_days)
    if not 1 <= retention_days <= 36500:
        raise ValueError("Invalid retention days")
    evidence = list(observe(tenant, apply=apply, after=after, limit=limit))
    return {
        "evidence": evidence,
        "payloads": redact(tenant, days=retention_days, apply=apply),
    }

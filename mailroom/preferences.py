"""Caller authorizes the tenant, subject and actor before invoking these services."""

from django.db import transaction
from django.db.models import Q

from .models import PolicyChange, PolicyEntry


def validate(*values):
    if any(
        not isinstance(v, str) or not v.strip() or len(v) > 128 or "\0" in v
        for v in values
    ):
        raise ValueError("Identifiers must be nonblank strings up to 128 characters")


@transaction.atomic
def _set(tenant, target, channel, kind, name, active, actor, reference):
    validate(tenant, target, channel, name, actor, reference)
    if type(active) is not bool:
        raise ValueError("Use a boolean decision")
    row, created = PolicyEntry.objects.select_for_update().get_or_create(
        tenant=tenant,
        target=target,
        channel=channel,
        kind=kind,
        name=name,
        defaults={"active": active},
    )
    if not created and row.active == active:
        return row
    if not created:
        row.active = active
        row.save(update_fields=["active"])
    PolicyChange.objects.create(
        entry=row, active=active, actor=actor, reference=reference
    )
    return row


def set_preference(*, tenant, target, channel, topic, enabled, actor, reference):
    return _set(tenant, target, channel, "preference", topic, enabled, actor, reference)


def set_suppression(*, tenant, target, channel, reason, blocked, actor, reference):
    return _set(tenant, target, channel, "block", reason, blocked, actor, reference)


def suppression_reason(*, tenant, target, channel, topic, default_enabled=False):
    validate(tenant, target, channel, topic)
    if type(default_enabled) is not bool:
        raise ValueError("Use a boolean default")
    entries = PolicyEntry.objects.filter(tenant=tenant, target=target, channel=channel)

    decisions = dict(
        entries.filter(
            Q(kind="block", active=True) | Q(kind="preference", name=topic)
        ).values_list("kind", "active")
    )
    if decisions.get("block"):
        return "channel_block"
    if "preference" in decisions:
        return "" if decisions["preference"] else "opted_out"
    return "" if default_enabled else "no_opt_in"


def check(job):
    if job.channel == job.topic == "":
        return ""
    return suppression_reason(
        tenant=job.plan.tenant,
        target=job.target,
        channel=job.channel,
        topic=job.topic,
        default_enabled=job.default_enabled,
    )

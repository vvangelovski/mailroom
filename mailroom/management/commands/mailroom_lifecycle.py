"""Offline restore and private, bounded terminal archives for the default database."""

import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from mailroom.models import Attempt, Delivery, RestoreBatch
from mailroom.preferences import validate


def snapshot(job):
    return {
        "delivery": job.pk,
        "source": job.plan.source,
        "event": job.plan.event_id,
        "rule": job.rule,
        "account": job.account,
        "operation": job.operation,
        "target": job.target,
        "state": job.state,
        "payload": job.payload,
        "attempts": [
            {
                "token": a.token,
                "outcome": a.outcome,
                "started": a.started,
                "finished": a.finished,
                "diagnostic": a.diagnostic,
                "reference": a.resolution,
                "actor": a.resolved_by,
                "resolved": a.resolved_at,
                "justification": a.justification,
                "batch": a.decision_batch,
                "restore_batch": a.restore_batch_id,
                "feedback": [
                    {
                        "id": f.pk,
                        "event": f.event_id,
                        "kind": f.kind,
                        "received": f.received,
                    }
                    for f in a.feedback.all()
                ],
            }
            for a in job.attempt_set.all()
        ],
    }


def archive(rows, tenant, path):
    # Publish a complete file without replacing an existing archive. If the DB
    # commit fails, the extra copy is preferable to erasing unarchived data.
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        temp = Path(folder) / "archive"
        with temp.open("x", encoding="utf-8") as stream:
            os.chmod(temp, 0o600)
            json.dump(
                {
                    "schema": 1,
                    "tenant": tenant,
                    "created": timezone.now(),
                    "deliveries": [snapshot(r) for r in rows],
                },
                stream,
                cls=DjangoJSONEncoder,
                allow_nan=False,
            )
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, path)
        if os.name == "posix":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)


class Command(BaseCommand):
    help = "Preview a terminal payload archive or quarantine restored work. Use --apply to commit."

    def add_arguments(self, p):
        p.add_argument("action", choices=["archive", "quarantine"])
        p.add_argument("--tenant", required=True)
        p.add_argument("--limit", type=int, default=100)
        p.add_argument("--apply", action="store_true")
        p.add_argument("--days", type=int)
        p.add_argument("--output")
        p.add_argument("--actor")
        p.add_argument("--reference")

    @transaction.atomic
    def handle(self, action, tenant, limit, apply, **opts):
        try:
            validate(tenant)
            if not 1 <= limit <= 1000:
                raise ValueError
            jobs = Delivery.objects.filter(plan__tenant=tenant).order_by("pk")
            if action == "archive":
                if (
                    not opts["days"]
                    or not 1 <= opts["days"] <= 36500
                    or (apply and not opts["output"])
                ):
                    raise CommandError(
                        "Provide --days and a new --output path for apply"
                    )
                cutoff = timezone.now() - timedelta(days=opts["days"])
                jobs = (
                    jobs.filter(state__in=["accepted", "failed"], due__lte=cutoff)
                    .exclude(payload={})
                    .exclude(attempt__resolved_at__gt=cutoff)
                    .exclude(attempt__feedback__received__gt=cutoff)
                )
                jobs = jobs.select_related("plan").prefetch_related(
                    "attempt_set__feedback"
                )
            else:
                if apply:
                    validate(opts["actor"], opts["reference"])
                    if getattr(settings, "MAILROOM_PAUSED", False) is not True:
                        raise CommandError(
                            "Stop workers and set MAILROOM_PAUSED=True before quarantine"
                        )
                jobs = jobs.filter(state__in=["ready", "retry"])
            if apply:
                jobs = jobs.select_for_update(of=("self",))
            rows = list(jobs[:limit])
            if rows and apply:
                ids = [row.pk for row in rows]
                if action == "archive":
                    archive(rows, tenant, Path(opts["output"]))
                    Delivery.objects.filter(pk__in=ids).update(payload={})
                else:
                    batch = RestoreBatch.objects.create(
                        tenant=tenant, actor=opts["actor"], reference=opts["reference"]
                    )
                    Attempt.objects.bulk_create(
                        [
                            Attempt(
                                delivery=row,
                                token=uuid4(),
                                outcome="unknown",
                                diagnostic="restore_gap",
                                restore_batch=batch,
                            )
                            for row in rows
                        ]
                    )
                    Attempt.objects.filter(restore_batch=batch).update(
                        finished=F("started")
                    )
                    Delivery.objects.filter(pk__in=ids).update(state="unknown")
            return json.dumps(
                {
                    "action": action,
                    "apply": apply,
                    "count": len(rows),
                    "ids": [row.pk for row in rows],
                }
            )
        except (OSError, ValueError) as exc:
            raise CommandError(
                "Invalid scope, audit fields or archive destination"
            ) from exc

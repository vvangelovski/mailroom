"""One source, one target per destination and a single dispatcher for this experiment."""

from dataclasses import asdict

from django.db import transaction

from .models import Delivery, Plan

ROUTES = ("email", "crm", "webhook")


class Throttled(Exception):
    pass


def direct(event, send):
    for destination in ROUTES:
        send(destination, asdict(event))


@transaction.atomic
def accept(event, routes=ROUTES):
    envelope = asdict(event)
    plan, created = Plan.objects.get_or_create(
        tenant=event.tenant, event_id=event.event_id, defaults={"envelope": envelope}
    )
    if plan.envelope != envelope:
        raise ValueError("Event identity reused with different content")
    if created:
        Delivery.objects.bulk_create(
            Delivery(plan=plan, destination=destination) for destination in routes
        )


def dispatch(send):
    for job in (
        Delivery.objects.filter(state__in=["ready", "retry"])
        .select_related("plan")
        .order_by("pk")
    ):
        # Persist uncertainty before I/O so a process crash cannot silently requeue a send.
        job.attempts += 1
        job.state = "unknown"
        job.save()
        try:
            send(job.destination, job.plan.envelope)
        except Throttled:
            job.state = "retry"
        except TimeoutError:
            continue
        else:
            job.state = "accepted"
        job.save(update_fields=["state"])

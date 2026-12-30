"""Bounded-cardinality, payload-free completion events for worker batches."""

from dataclasses import dataclass
from time import monotonic

from django.conf import settings


@dataclass(frozen=True, slots=True)
class DeliveryEvent:
    outcome: str
    duration_ms: float
    batch_size: int


def emit(outcome, started, size=1):
    observer = getattr(settings, "MAILROOM_OBSERVER", None)
    if observer is not None:
        try:
            observer(DeliveryEvent(outcome, (monotonic() - started) * 1000, size))
        except Exception:  # noqa: BLE001 - monitoring must never trigger a retry
            return


def opentelemetry():
    """Create a callback using the application's configured OTel meter."""
    from opentelemetry import metrics

    meter = metrics.get_meter("mailroom")
    counter = meter.create_counter("mailroom.delivery.outcomes")
    elapsed = meter.create_histogram("mailroom.delivery.duration", unit="ms")

    sizes = meter.create_histogram("mailroom.delivery.request_size", unit="{delivery}")

    def observe(event):
        sizes.record(event.batch_size, {"outcome": event.outcome})
        attrs = {"outcome": event.outcome, "batch_size": event.batch_size}
        counter.add(1, attrs)
        elapsed.record(event.duration_ms, attrs)

    return observe


class Prometheus:
    """One process, no server. Mount the exposition behind application access checks."""

    def __init__(self):
        from threading import Lock

        self._lock = Lock()
        self._counts = {}
        self._seconds = {}

    def __call__(self, event):
        if (
            event.outcome not in ("accepted", "retry", "failed", "unknown", "lost")
            or type(event.batch_size) is not int
            or not 1 <= event.batch_size <= 10
        ):
            raise ValueError("Invalid worker labels")
        key = (event.outcome, event.batch_size)
        with self._lock:
            self._counts[key] = self._counts.get(key, 0) + 1
            self._seconds[key] = self._seconds.get(key, 0) + event.duration_ms / 1000

    def render(self):
        lines = []
        with self._lock:
            for name, values in (
                ("mailroom_delivery_total", self._counts),
                ("mailroom_delivery_seconds_total", self._seconds),
            ):
                lines.append(f"# TYPE {name} counter")
                for (outcome, size), value in sorted(values.items()):
                    lines.append(
                        f'{name}{{outcome="{outcome}",batch_size="{size}"}} {value}'
                    )
        return "\n".join(lines) + "\n"


def observers(*callbacks):
    def observe(event):
        for callback in callbacks:
            try:
                callback(event)
            except Exception:  # noqa: BLE001, S112 - one exporter cannot suppress another
                continue

    return observe


def capacity(*, tenant, account, per_second, attempt_micros, read_micros=0, reads=0):
    """Observed attempts are an upper estimate of submitted writes."""
    from math import ceil

    from django.db.models import Count, Q, Sum
    from django.utils import timezone

    from .models import Delivery
    from .preferences import validate

    validate(tenant, account)
    if (
        any(type(x) is not int or x < 0 for x in (attempt_micros, read_micros, reads))
        or type(per_second) is not int
        or per_second < 1
    ):
        raise ValueError("Use nonnegative integer prices and positive service rate")
    now = timezone.now()
    totals = Delivery.objects.filter(plan__tenant=tenant, account=account).aggregate(
        attempts=Sum("attempts", default=0),
        ready=Count(
            "pk",
            filter=Q(state__in=["ready", "retry"], due__lte=now)
            & (Q(expires_at=None) | Q(expires_at__gt=now))
            & (Q(not_before=None) | Q(not_before__lte=now)),
        ),
        holds=Count("pk", filter=Q(state="unknown")),
    )
    return {
        **totals,
        "drain_seconds": ceil(totals["ready"] / per_second),
        "estimated_micros": totals["attempts"] * attempt_micros + reads * read_micros,
    }

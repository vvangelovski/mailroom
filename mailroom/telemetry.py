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

    def observe(event):
        attrs = {"outcome": event.outcome, "batch_size": event.batch_size}
        counter.add(1, attrs)
        elapsed.record(event.duration_ms, attrs)

    return observe

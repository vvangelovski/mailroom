# Delivery windows and cancellation

See how to [replace a reminder when a visit moves](use-cases.md#decide-who-receives-a-message-and-when).

Stop old workers before migrating through 0012_revision_and_quarantine. Upgrade
producers and workers together. Older workers cannot enforce deadlines.
Existing deliveries have no window and keep their current due times.

With USE_TZ enabled, set either or both optional keyword arguments on
Route or Notification. Use aware datetimes. The following schedules a
reminder for tomorrow with a two-hour claim window.

```python
from datetime import timedelta
from django.utils import timezone
from mailroom.api import Notification, enqueue

start = timezone.now() + timedelta(days=1)
plan = enqueue(
    tenant="north",
    source="bookings",
    event_id="reminder-42",
    event={"booking": 42},
    routes=lambda: [
        Notification(
            "v1",
            "smtp",
            "send",
            "member:9",
            {"booking": 42},
            channel="email",
            topic="reminders",
            not_before=start,
            expires_at=start + timedelta(hours=2),
        )
    ],
)
```

The first plan freezes the window. Replaying the same event identity and
content returns the original plan. Use a new event ID for a replacement.
Start is inclusive and expiry exclusive. An already elapsed window creates
an expired job. Notification opt-in still applies at planning and claim.
A future job remains ready until claimed. Run the regular worker periodically.
Spacing, availability and retry backoff can delay dispatch beyond the start.

## Cancel one destination

Authorize tenant and actor in your application before calling this service.
Use opaque references without recipient data.

```python
from mailroom.scheduling import cancel

stopped = cancel(
    tenant="north",
    delivery_id=plan.deliveries.get().pk,
    actor="staff:7",
    reference="ticket-123",
)
```

True means cancelled, including repeated cancellation. The first actor,
reference and timestamp survive retries. Only ready and retry jobs can be
cancelled. False means another state won, including a claim or expiry.
A missing or foreign job raises Delivery.DoesNotExist. Wrap cancellation
and the related business change in one transaction if needed.

The worker closes elapsed ready and retry jobs even during account cooldown
or backoff. Expiration is processed in bounded batches. The deadline applies
at claim time and cannot recall a claimed message. An unknown outcome still
needs reconciliation. Confirmed acceptance is preserved. A rejected unknown
that would retry after expiry closes as expired. Cancelled and expired jobs
discard their payload and retain attempt history.

Worker output uses deadline_expired for elapsed windows. The existing
expired counter counts abandoned worker leases. Backroom exposes both new
terminal states and shows windows and cancellation details on the job page.
Use PostgreSQL for multiple workers and a single writer on SQLite.

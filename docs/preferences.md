# Notification preferences and suppression

See how [topic choices and channel blocks](use-cases.md#decide-who-receives-a-message-and-when) affect a waiting reminder.

A Notification is a Route with a channel and topic. The application identifies the tenant and recipient, authorizes the caller and chooses stable opaque IDs. Mailroom stores decisions and applies them when planning and claiming notification work. There is no public preferences endpoint.

## Recipient choices

```python
from mailroom.api import Notification, enqueue
from mailroom.preferences import set_preference, set_suppression

recipient = dict(tenant="workshop-1", target="member:9", channel="email")
set_preference(
    **recipient,
    topic="confirmations",
    enabled=True,
    actor="member:9",
    reference="settings-18",
)

plan = enqueue(
    tenant=recipient["tenant"],
    source="booking",
    event_id="confirmed-42",
    event={"id": 42},
    routes=lambda: [
        Notification(
            "v1",
            "email",
            "confirm",
            recipient["target"],
            {"reservation": 42},
            channel="email",
            topic="confirmations",
        )
    ],
)

# A later opt-out applies to the waiting job when the worker claims it.
set_preference(
    **recipient,
    topic="confirmations",
    enabled=False,
    actor="member:9",
    reference="settings-19",
)
```

A topic is shared across rules and accounts for the same tenant, recipient and channel. Use the same channel identifier across providers. Do not reuse recipient identifiers. Set default_enabled=True only where your application explicitly wants delivery without a recorded preference. An explicit opt-out always wins over this default.

## Channel blocks

```python
set_suppression(
    **recipient, reason="bounce", blocked=True, actor="provider", reference="bounce-17"
)
set_suppression(
    **recipient, reason="bounce", blocked=False, actor="staff:3", reference="ticket-82"
)
```

A block overrides all topic preferences on that channel, including explicit opt-ins. Each reason is independent. Removing a bounce block leaves a complaint block in effect. Use stable reason codes and opaque references. Authenticate provider callbacks and authorize staff before changing policy. Repeating the current decision is a no-op. PolicyChange records each transition with actor, reference and timestamp in the same transaction as PolicyEntry.

Use suppression_reason(**recipient, topic="confirmations") to preview the current decision. An empty string means allowed. Otherwise the reason is channel_block, opted_out or no_opt_in. Mailroom checks again on each eligible claim. A new decision cannot recall a message already claimed or sent.

Suppressed jobs retain their identity and reason, discard the queued payload and consume no new provider attempt. Earlier attempts remain visible. Opting back in does not revive them. A deliberate new notification needs its own event ID. Unknown outcomes still require reconciliation before any retry.

## Upgrade

Stop old workers, apply migrations through 0004 and restart all workers and producers. Older workers cannot enforce these rules. Existing deliveries and plain Route objects retain their previous behavior, including email. Switch human-facing producers to Notification and review any pre-existing queue before enabling dispatch. Never classify a CRM write as a customer notification merely because it references the same member. Apply separate data-sharing and destination authorization rules.

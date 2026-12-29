# Email provider feedback

See how a trusted callback can [resolve an uncertain submission](use-cases.md#investigate-a-missing-reply).

Migrate through 0006. This optional endpoint consumes a normalized relay
protocol. You operate the relay and verify the original provider callback
with its provider-specific mechanism before translating it. Use TLS and
a distinct random secret of at least 32 bytes for each source. Restrict
network access and rate-limit the endpoint. Never give a client the secret.

Enable `"feedback": True` in the Email adapter options. Use Notification
with channel="email" and a stable target for a single mailbox. The adapter
adds X-Mailroom-Attempt, a UUID unique to this attempt. Ensure your provider
returns it as trusted metadata associated with the original outbound message.
Never trust headers copied from inbound mail or allow callers to pick a
recipient. If your provider cannot correlate attempts, leave this disabled.
An attempt ID alone cannot authenticate a feedback request.

In settings, using a hex-encoded random secret:

```python
import os

MAILROOM_FEEDBACK = {
    "north-smtp": {
        "tenant": "north",
        "account": "smtp",
        "secret": bytes.fromhex(os.environ["NORTH_RELAY_KEY"]),
    }
}
```

Mount explicitly in your project URL configuration, independently of the inbox.

```python
from django.urls import path
from mailroom.feedback import receive

urlpatterns = [path("private/feedback/<slug:source>/", receive)]
```

## Relay format

Send a POST to /private/feedback/north-smtp/ with a UTF-8 JSON body up to
4096 bytes. Sign the exact bytes sent. The timestamp is Unix seconds within
five minutes. Re-sign retries with a fresh timestamp and the same provider
event ID. Use opaque IDs of 1–128 ASCII letters, digits or . _ : - only.
Include no address, message body or raw provider response.

```python
import hmac, json, time

source = "north-smtp"
stamp = str(int(time.time()))
body = json.dumps(dict(event_id=provider_event_id, attempt=attempt_uuid_string,
                       kind="delivered")).encode()
signed = f"{stamp}.{source}.".encode() + body
headers = {
    "Content-Type": "application/json",
    "X-Mailroom-Timestamp": stamp,
    "X-Mailroom-Signature": "sha256=" + hmac.digest(secret, signed, "sha256").hex(),
}
```

- accepted and delivered confirm an unknown attempt via the existing reconciliation service. Acceptance alone does not prove inbox delivery.
- hard_bounce and complaint each block future email notifications for that tenant and target across topics and accounts. These events leave unknown outcomes for review. Only an authorized policy change removes a block.
- soft_bounce records evidence only. No feedback schedules a resend or reverses a manual decision. Late events remain available via attempt.feedback ordered by received. Arrival order does not establish provider order.

204 acknowledges a recorded event or exact replay. 409 means the worker
has not finished or an event ID was reused with inconsistent evidence.
Retry briefly with backoff, then investigate. 404 indicates unknown source
or unmatched tenant, account, channel or attempt. Check configuration for
403 (signature/time), 400 (payload), 413 (size) or 503 (secret). Keep
feedback records for the full deduplication period. The endpoint stores
normalized evidence in the application database. Review retention requirements
for your deployment.

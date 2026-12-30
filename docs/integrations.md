# Email, REST and transactional receivers

Run `python manage.py migrate mailroom` before enabling these integrations.
Migration 0013 adds receipt and daily spend tables. Rolling it back drops
deduplication history and budget counters. Retain both across restores.

## Django email with Resend

Set the sender to a verified address. Choose the topic and consent default
for your application. The example requires an existing opt-in.

```python
import os

EMAIL_BACKEND = "mailroom.email.QueueBackend"
DEFAULT_FROM_EMAIL = "orders@example.org"
MAILROOM_EMAIL = {
    "tenant": "shop",
    "account": "outgoing",
    "sender": DEFAULT_FROM_EMAIL,
    "topic": "orders",
    "default_enabled": False,
}
MAILROOM_DESTINATIONS = {
    ("shop", "outgoing"): {
        "adapter": "mailroom.email.Resend",
        "options": {"token": os.environ["RESEND_API_KEY"]},
    },
    ("shop", "warehouse"): {
        "adapter": "mailroom.adapters.REST",
        "options": {
            "url": "https://warehouse.example.org/orders",
            "operation": "create",
            "method": "POST",
            "token": os.environ["WAREHOUSE_TOKEN"],
        },
    },
}
```

Use Django's `send_mail` with one recipient and optional `html_message`.
See [queue semantics and limitations](adoption.md). Run the registry worker
with `python manage.py mailroom_work`. Upgrade workers before producers
so old workers cannot silently omit HTML. Keep the sender stable until
queued work drains. The address, subject, text and optional HTML are sensitive.

Resend gets a stable Idempotency-Key per delivery. A successful response must
include a nonempty message ID. This confirms submission only. The adapter
does not persist that ID or query Resend. A timeout or malformed success
stays unknown. Never depend on indefinite provider deduplication.
See [Resend idempotency](https://resend.com/docs/dashboard/emails/idempotency-keys).

REST accepts POST, PUT or PATCH at a fixed HTTPS endpoint. Use e.g.
`Route("order-v1", "warehouse", "create", "order-42", {"order": 42})`.
The JSON body is the payload. The target participates in identity and does
not change the URL. Use a dedicated account per operation. Only use endpoints
where 2xx means accepted, 429 means no effect, and ordinary 4xx errors are
definite rejections. Redirects, 408, 409 and server errors remain ambiguous.
The receiver must enforce Idempotency-Key to deduplicate.

## Signed transactional receiver

Pair this view with the signed Webhook adapter, which uses a different
protocol from REST. Bind tenant, source and a unique high-entropy secret
in server configuration. Limit request size at the proxy. The endpoint is
machine-only and does not authorize requests via cookies.

```python
from django.conf import settings
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from mailroom.receiver import webhook
from .services import record_order


@csrf_exempt
def orders(request):
    try:
        webhook(
            request,
            tenant="shop",
            source="warehouse",
            secret=settings.WAREHOUSE_SIGNING_SECRET,
            handle=record_order,
        )
    except ValueError:
        return HttpResponse(status=400)
    return HttpResponse(status=204)
```

The receiver checks the raw body signature and a five-minute timestamp
window. Identical retries return False and conflicting bodies raise ValueError.
The handler runs once per committed identity, on the default database in
the same transaction as the receipt. Raise to roll back both. Enqueue
outbound work inside the transaction and avoid network calls there.
For another authenticated protocol, call `mailroom.receiver.receive` with
tenant, source, identity, body bytes and handle after verifying the sender.
Receipts store a body digest and identity, never a replayable raw payload.
Use opaque IDs. Removing receipts reopens the replay window.

## Preview, limits and recovery

Use `mailroom.controls.preview` with the enqueue arguments except event,
plus `prices={"warehouse": 2}` and optional
`renderers={"warehouse": lambda job: job.payload["order"]}`. Supply pure
route and rendering functions. The preview evaluates current preferences
and scheduling without writing a plan. Keep the result private.

To wrap a single-delivery adapter, use this registry entry instead of
the warehouse entry above. Construct adapters after Django app setup,
for example inside a destination resolver.

```python
from mailroom.adapters import REST
from mailroom.controls import Controlled


def warehouse_entry(primary_url, standby_url, healthy):
    return {
        "adapter": Controlled,
        "options": {
            "versions": {"order-v1": REST(url=primary_url, operation="create")},
            "standby": {"order-v1": REST(url=standby_url, operation="create")},
            "available": healthy,
            "units": 2,
            "daily_limit": 500,
        },
    }
```

Use distinct immutable rule names per schema. Keep old adapters registered
until drained. Missing versions fail closed. The availability callable takes
a job. Only explicit False before the first attempt selects standby.
No exception triggers an alternate send. Use equivalent endpoints sharing
deduplication history. The wrapper does not forward provider-specific
receipt probes, native batching or capability declarations.

The worker reserves integer cost units per tenant/account per UTC day
before each transport call. Failed attempts and interruptions consume the
reservation. Use a conservative fixed price covering both endpoints.
Exhaustion delays work until midnight, subject to normal attempt limits.
These are estimated costs, independent of provider invoices.

Call `mailroom.controls.timeline(tenant="shop", source="orders", event_id="42")`
for ordered plan, attempt, resolution and feedback timestamps.
For periodic maintenance run this command from an existing scheduler:

```sh
python manage.py mailroom_maintain shop --retention-days 30 --limit 100
```

By default this probes supported providers but makes no local changes.
Pass `--apply` to confirm positive evidence and clear eligible accepted
or failed payloads. Follow next_after with --after for subsequent pages,
restarting at zero on the next sweep. The limit applies to probes only.
Redaction preserves targets, including email addresses, and audit metadata.
It does not erase backups. Authorize tenant access before using these APIs.

For offline testing use [provider conformance](conformance.md) and
`mailroom.conformance.verify_replay(factory, job)`. The fixture must return
an isolated adapter and a zero-argument effect counter. Simulate one applied
write followed by Uncertain, then acknowledge a repeated key without a second
effect. Never use this intentional replay against a live provider.

## Transactional inbox and outbox

Apply migration 0014. For deferred handling replace the synchronous webhook
call with `stage_webhook(request, tenant="shop", source="orders", secret=...)`
from `mailroom.receiver`. Return success only after the staging transaction
commits. For other protocols authenticate first and call `stage` with the
same tenant, source, identity and raw body used by receive. Both staging
functions return (receipt, created). Use one mode per source because the
synchronous and deferred APIs share receipt identities.

Process pending records in your worker. Use a trusted handler per tenant and
source. The example assumes record_order writes only to the default database.

```python
from mailroom.planner import Route
from mailroom.receiver import pending, process
from .services import record_order


def apply_order(data):
    record_order(data)
    return [Route("order-v1", "warehouse", "create", str(data["order"]), data)]


scope = {"tenant": "shop", "source": "orders"}
for cursor, identity in pending(**scope, limit=100):
    process(**scope, identity=identity, handle=apply_order)
```

Use the same source at staging and processing. Reserve the outbox source
`mailroom.inbound` for this API. Each process call locks one staged record,
runs the handler, snapshots the returned routes, links the plan and clears
the inbound payload in one default-database transaction. Repeated calls
return the same plan. Outbound payloads follow their own retention policy.
The normal Mailroom worker performs delivery after commit.

On an exception the input remains pending. Catch errors outside process,
record the failed identity, and page past it with after=cursor. Restart
at zero for the next retry sweep. The application owns backoff and alerts.
Never perform external effects inside the handler. SQLite can raise a lock
error under concurrent writes. Retry the whole transaction. Keep receipt
history and drain pending records before reversing migration 0014.

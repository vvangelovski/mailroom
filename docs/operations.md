# Operating Mailroom

Use the [workshop examples](use-cases.md#operate-multiple-accounts) to choose limits, isolate credentials and handle throttling.

[First delivery](getting-started.md) uses only Django. Upgrade through 0010
with older workers stopped. These tools run on the default database.
Use PostgreSQL for concurrent workers. Restrict command access to authorized
operators. Use a private queue database and keep payloads minimal.

## What should I do with this delivery?

Check the tenant, destination and latest attempt before acting. A plan can
contain both a successful email and an uncertain CRM update. Investigate the
CRM attempt independently so the email stays untouched.

| Delivery state | What it means | Next action |
| --- | --- | --- |
| `ready` | Queued for a first attempt | Check due time, worker availability, pause settings and account limits. |
| `sending` | A worker owns the lease | Check the worker. A stalled worker might already have contacted the provider. |
| `retry` | Another attempt is eligible under policy | Check the due time, remaining attempts and deadline. Let the worker schedule it. |
| `unknown` | The outcome needs evidence | Follow the procedure below. Never infer rejection from silence. |
| `accepted` | Mailroom recorded acceptance | Check separate delivery feedback for a later bounce or complaint. |
| `failed` | A refusal or exhausted attempts ended processing | Inspect the diagnostic and correct the underlying cause before planning another action. |
| `suppressed` | Policy prevented sending | Review [preferences and blocks](preferences.md). Respect the recipient's choice. |
| `expired` or `cancelled` | The claim window closed or pending work was cancelled | Check [scheduling history](scheduling.md) before creating a replacement. |

An expired **lease** can leave an uncertain attempt. An expired **delivery
window** prevents a new claim. Neither reverses a remote write. After a
database restore, use the [restore procedure](lifecycle.md) before starting workers.

## Resolve uncertain outcomes

```sh
python manage.py mailroom_ops stats --tenant north --age 3600 --alert
python manage.py mailroom_ops observe --tenant north --limit 100
python manage.py mailroom_ops resolve --tenant north --file evidence.json --actor staff-7 --justification "Checked dispatch journal against inspection IDs"
python manage.py mailroom_ops redact --tenant north --days 30
```

Stats counts all states. With --alert it exits nonzero when an account reaches an [incident threshold](#incident-thresholds). Observe performs remote reads even during preview. SDK providers can
return a [matching receipt](providers.md#receipt-lookup). For boolean
probes, only literal True confirms a result. No negative read authorizes a retry. Page using --after with the
last attempt ID. Apply confirms independently per attempt.

Resolve expects an array of up to 1,000 decisions (1 MiB total), each with
token (attempt UUID), accepted (JSON boolean) and reference (opaque receipt
or ticket). Verify the provider and ensure the old worker stopped before a
negative decision. False may authorize another attempt. Apply is atomic
across the file. A stale token or duplicate aborts the batch. The apply command
requires `--justification` with 1–128 characters. Use a short, non-sensitive
reason explaining the match. Each batch shares an audit ID. The preview
validates the file without writing. Keep the reviewed file unchanged until
apply, which reads the path again.

Add --apply to observe, resolve or redact only after reviewing the preview.
Redaction clears payloads of terminal accepted and failed deliveries older
than the specified number of days, accounting for recent manual resolutions.
It preserves plan identity, targets, separate inbox entries, attempt logs
and evidence. It cannot remove provider copies or backups. Keep secrets
and sensitive content outside delivery payloads.

## Supervise workers

Run `python manage.py mailroom_work --loop --limit 100 --idle-seconds 5`.
Each active batch prints JSON. SIGTERM stops new claims after current work.
Provide a grace period beyond provider timeout, restart failed processes
and monitor the unknown count. The lease remains 60 seconds. Expired leases
become unknown. A batch without --loop exits after one pass.

For a noisy tenant, add `--fair` to mailroom_work or call `work(fair=True)`.
Each batch snapshots tenants with ready or retrying deliveries and takes
one eligible job per tenant in rotation. The last recorded attempt seeds
the next rotation, even for one-item batches. Within a tenant the oldest
due work wins. Tenants without eligible work wait for the next batch. This
is best effort across multiple processes and adds a tenant scan. The
default remains global due-time order. Keep one worker on SQLite.

Use [the restore procedure](lifecycle.md) before resuming from an old
snapshot. MAILROOM_PAUSED stops new worker batches and lease processing.
It does not pause planning or feedback.

## Dynamic destinations

Set MAILROOM_DESTINATION_RESOLVER to a callable or dotted path accepting
(tenant, account). Return a trusted adapter and options mapping as in
[adapters](adapters.md). With the resolver enabled no static adapter fallback
is used. Bind the pair permanently to one remote account. Authorize every
lookup and restrict network egress. Resolve credentials at runtime. Policy
limits still come from MAILROOM_DESTINATIONS for that pair. Missing or
invalid configuration fails closed. A configured MAILROOM_SEND bypasses
the registry.

## Optional Anymail

Install `python -m pip install '.[anymail]'`. In AppConfig.ready call
`mailroom.contrib.anymail.connect(resolve)`. Authenticate Anymail's original
webhooks. The callback receives sender, event and esp_name. Return None to
ignore or (tenant, account, attempt_uuid) from a trusted provider message
mapping. Do not trust recipient-provided metadata. Require a stable provider
event ID. Events without one are ignored. Use distinct event namespaces
when mixing relays. Sent and delivered confirm acceptance. Complaints block the
recipient. Deferred events and unclassified bounces record a soft bounce.
Only a bounced event with RejectReason.INVALID blocks by default. Supply
connect(resolve, permanent=your_predicate) to replace that rule when your
provider supplies definitive evidence. The predicate receives the same
arguments as resolve. Only literal True authorizes a hard bounce.
Existing blocks remain in force. Review them against original provider
evidence before lifting any. Retry an early callback after the worker finishes.

Set MAILROOM_CLASSIFY_ANYMAIL=True only for single-submission backends
whose API guarantees that 429 means no acceptance. Disable hidden transport
retries and failover. The default remains off. All-recipient refusal, invalid
addresses, serialization errors, unsupported features and API responses
400, 401, 403, 404, 405, 413, 415 and 422 fail the delivery. A 429 uses
normal backoff with Retry-After as a lower bound in whole seconds. Unsupported
headers (including dates), inconsistent status codes, timeouts and 5xx errors
stay unknown. Test with synthetic signals and API errors before enabling.

## Compatibility

See the [supported entry points](providers.md) for the application contract.
Migration 0008 adds account counters. The optional bridge uses Anymail 15.
The [recorded sandbox run](../verification/README.md#recorded-sandbox-run)
verified HubSpot and Postmark acceptance. A [separate AWS rehearsal](../verification/RECOVERY.md#recorded-aws-run)
confirmed one sandbox callback after worker loss. Production reliability remains unmeasured. The package has no required Rooms dependencies.

## Bounded observation and workload

For an account whose read API can lag behind a write, set
`MAILROOM_OBSERVE_BACKOFF = {("north", "crm"): (1, 2, 4)}` and run
`python manage.py mailroom_ops observe --tenant north --max-wait 7`.
The default wait budget is zero. Configure at most three additional read
attempts per row with delays of 1 to 60 whole seconds. All rows share the
sleep budget of up to 60 seconds. Set timeouts on the adapter separately.

A missing result or temporary failure can trigger another read. A provider
delay reported via `Retryable(after=...)` sets a minimum. If the sweep cannot
wait, it skips that account for the remainder of the invocation. Honor
`retry_after` in the scheduler between invocations. An operator decision or
callback during the wait stops further reads for that attempt.

Output includes the account, original hold cause, status, probe count, seconds
waited and provider delay. A rejected read does not establish whether the
write succeeded. Raw provider errors are excluded. Restrict output to staff
who can access the tenant's attempt identifiers.

Stats reports counts over retained history. Reserve `mailroom.feedback` and
`mailroom.observe` for automated resolutions. All other resolutions count
as operator decisions. Decisions per 1,000 use the retained delivery count.
Mean resolution time measures milliseconds from attempt finish to resolution,
including zero for early feedback. Empty denominators yield null. Track
operator minutes separately.

## Incident thresholds

Configure limits per tenant. Each destination is evaluated independently.

```python
MAILROOM_ALERTS = {
    "north": {"age": 900, "holds": 5, "backlog": 200, "failures": 3},
}
```

Run `python manage.py mailroom_ops stats --tenant north --alert` from a
monitor. It prints JSON and exits nonzero if any threshold is met. The
dashboard shows the same alerts. Route the exit status through your existing
monitoring system. Mailroom does not send a separate alert email.

| Setting | Trigger |
| --- | --- |
| age | At least one unresolved attempt has been held this many seconds. Defaults to 3,600. Override with --age. |
| holds | Count of uncertain deliveries reaches the limit. |
| backlog | Ready or retrying work has reached its due and start times, including work waiting for account cooldown. |
| failures | Consecutive failure count in the account window reaches the limit. |

Count thresholds are disabled unless set to a positive integer. Configure
the [destination policy](providers.md) with a failure_limit at least as high
as the failures threshold. The window counter is capped at that limit.
It measures local outcomes and can include throttles or lost replies.
A cooldown may also reflect ordinary spacing or quota limits.

During an outage, check the affected account and oldest due work. Keep
workers supervised. They resume eligible jobs when the window opens. After
the provider recovers, preview an observation sweep, apply matching receipts,
then review the remaining holds with independent evidence. Run stats again
to confirm recovery. A quiet account with no new send may retain its last
failure count. Never clear a hold solely because the cooldown elapsed.

# Provider contract v1

See how a shipping or dispatch provider can [prove acceptance after a lost reply](use-cases.md#investigate-a-missing-reply).

For application code import from mailroom.api after Django setup. Provider
modules can import mailroom.sdk before setup. The package remains pre-release.
The v1 compatibility boundary covers the documented entry points, delivery
identity, exceptions and outcomes. Keep model internals, private functions
and provider response bodies outside application contracts.

A synchronous provider implements deliver(message). Message contains tenant,
account, operation, target, a private copy of the payload and idempotency_key.
Forward the key to receivers that support it. Return None on acceptance.
Raise Rejected for definite permanent refusal, Retryable(after=seconds) for
definite temporary refusal, and Uncertain for a possible write. Retry delays
are whole seconds from zero through one year. If you implement observed(message),
only literal True can confirm acceptance. Other results leave a delivery held.
Unexpected errors do not authorize retries.

Use [the executable example](getting-started.md) and test your adapter with
check_adapter(factory, job) using an isolated sandbox. The factory receives
accepted, rejected, retryable, unknown and confirmed in order. In the final
case simulate a lost acknowledgement and a successful probe. This helper
actually calls deliver. Never run it against a production provider.
[The test suite](../trial/test_sdk.py) gives the full fake implementation.

## Account limits

Configure MAILROOM_DESTINATIONS per (tenant, account). Use adapter
mailroom.sdk.Adapter, options {"provider": your_instance} and a policy such
as {"quota": 30, "period": 60, "failure_limit": 3, "cooldown": 120}.
Workers serialize each account through a database lease. Quota counts claims,
including failed sends, in a fixed window starting with its first claim.
Spacing still applies and adjacent windows may burst. Consecutive temporary
or ambiguous failures pause claims at the threshold. After cooldown the next
claim tests recovery. A further failure renews the pause. Acceptance or
definite permanent refusal clears the counter. The longest applicable
spacing, quota, cooldown and provider throttle wins. An uncertain job stays
held independently. Quota and failure_limit default to zero (off).

Use the registered worker for limits. Custom work(send) and MAILROOM_SEND
bypass registration. With dynamic resolution put policy in the static mapping.
Multiple accounts sharing provider credentials need an upstream shared limit.

[Run the expanded provider contract suite](conformance.md) for submission,
boolean observation and delayed receipt integrations.

## Upgrades

See the [0012 upgrade and rollback contract](release.md#upgrade-from-schema-0011) before replacing workers.

Stop workers, back up the database, run python manage.py migrate and restart
all processes with identical settings. Migration 0008 preserves pending work,
leases and existing next-available times. Downgrading loses the new counts.
Back up before downgrading, drain claims first and allow a full rate window
before resuming. Existing planner and worker imports remain supported.
Migration 0009 adds the justification and batch ID to attempts. Existing
attempts retain their evidence with an empty reason and no batch ID. Reversing
0009 discards those new audit fields. The Python reconciliation APIs accept
an optional justification for compatibility. The operator UI and CLI require
one for new manual decisions.
Migration 0010 adds [restore batch audit records](lifecycle.md) and preserves
existing pending deliveries. Changes to v1 require a documented transition and a compatibility test.

## Recovery benchmark

Run MAILROOM_BATCH=1000 bash postgres.sh with the trial requirements and
Podman. On PostgreSQL 16 locally the run took 48.7 seconds for 1,000 plans
and 3,000 attempts. Two waves of definite temporary failures preceded
1,000 unique acceptances. The worker used a simulated clock for retry delays
and a local fake receiver. This measures database and worker work for one
account with one worker. It cannot predict live provider throughput.

## Receipt lookup

The experimental Receipt type is additive. Existing providers may keep
observed(message). For stronger correlation implement a read-only method
on your SDK provider, for example

```python
from mailroom.sdk import Receipt


def lookup_receipt(self, message):
    account = self.accounts[message.tenant, message.account]
    row = account.lookup(message.idempotency_key)
    if row and row.accepted and row.target == message.target:
        return Receipt(row.external_key, row.receipt_id)
    return None
```

Use the identity returned by the remote system. Copying the requested key
onto an unrelated response would defeat the check. Require evidence of the
intended operation and revision. Keep the reference non-sensitive, nonblank
and at most 128 characters. Do not return a response body.

When this method exists, the SDK defers recovery to observe and bypasses
the legacy immediate boolean probe. After a timeout or abandoned lease,
inspect list(observe(tenant)) outside transactions. Run with apply=True
to record the matching reference and actor mailroom.observe. Schedule
bounded sweeps per tenant and advance the cursor with after=last_id within
each pass. Revisit unresolved rows on the next pass. Missing, mismatched or
unavailable evidence leaves the attempt held. A provider key alone never
authorizes replay. The five-case check_adapter helper supports both
immediate probes and delayed receipts. Test receipt-based recovery with a worker and a sweep as
in [the recovery tests](../trial/test_recovery.py).

## Native batches

Use this for independent machine deliveries that share a tenant and account.
A single worker call claims at most ten due jobs, commits a distinct lease
and attempt per entry, then calls the provider outside the transaction.
Run outside an atomic block. SQLite supports one worker. PostgreSQL skips
locked deliveries while workers coordinate through the account window.

```python
from mailroom.batch import work_batch
from mailroom.capabilities import capabilities

info = capabilities("north", "dispatch")
if info.batch_size > 1 and info.retry_owner == "mailroom":
    counts = work_batch("north", "dispatch", limit=10)
```

This processes one request at most. Poll with backoff when no work is due.
An empty result can mean another worker owns the account. The expired count
covers the worker's global lease sweep. Use the ordinary worker for recipient
notifications, spacing, quotas, circuit breakers or tenant rotation. Stop
batch polling for rollback and resume ordinary workers after in-flight
calls finish. Review unknown attempts before replay.

For a custom adapter implement both `send(job, identity)` and
`send_batch(messages)`. Declare `Capabilities(batch_size=10, retry_owner="mailroom")`
on the registered adapter. Return one result per input in input order.

| Entry result | Worker action |
| --- | --- |
| None | Record acceptance |
| Retryable(after=5) | Back off within the attempt limit and respect the account delay |
| Rejected() | Fail this entry |
| Uncertain() or an unexpected value | Hold this entry |
| Exception or wrong result count | Hold the whole unresolved request |

Return exception **instances** for individual entries. An expired lease
wins over a late result. The application should keep provider calls below
the 60-second lease. Avoid batching dependent operations. A later revision
may succeed while an earlier revision is waiting for retry.

## Interpret capabilities

The experimental `mailroom.capabilities` interface describes adapter
behavior. Defaults assume no idempotency, no receipt lookup, unspecified
retry ownership and one entry. A convergence probe can show current CRM
state. A receipt can prove a specific write. Authenticated feedback requires
a configured and trusted ingestion path. None of these declarations permits
automatic replay after a timeout. See [AWS contracts](aws.md).

## Observe worker completions

Set `MAILROOM_OBSERVER` to a callable accepting a frozen DeliveryEvent.
It receives outcome, duration_ms and batch_size after completion. Timing
starts just before dispatch and includes the database finish. Each batch
entry reports the shared request duration. Suppressions, idle polls and
lease sweeps are outside this metric. Observer failures cannot repeat a
send. Keep callbacks short and monitor exporter health independently.

For OpenTelemetry install `python -m pip install '.[telemetry]'`, configure
your application's meter provider and set `MAILROOM_OBSERVER = opentelemetry()`
using `mailroom.telemetry.opentelemetry`. Chart the
`mailroom.delivery.outcomes` counter by outcome and the
`mailroom.delivery.duration` histogram in milliseconds by batch size.
Investigate increases in unknown or lost outcomes alongside the
[operator queue](operations.md). No payload, address, tenant or token is
included in these measurements.

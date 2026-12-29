# Operating Mailroom

[First delivery](getting-started.md) uses only Django. Upgrade through 0008
with older workers stopped. These tools run on the default database.
Use PostgreSQL for concurrent workers. Restrict command access to authorized
operators. Use a private queue database and keep payloads minimal.

## Resolve uncertain outcomes

```sh
python manage.py mailroom_ops stats --tenant north --age 3600 --alert
python manage.py mailroom_ops observe --tenant north --limit 100
python manage.py mailroom_ops resolve --tenant north --file evidence.json --actor staff-7
python manage.py mailroom_ops redact --tenant north --days 30
```

Stats counts all states and exits nonzero with --alert when any unresolved
attempt has aged past the seconds threshold. Observe calls the adapter's
read-only observed(job) even during preview. Only literal True may confirm
a result. No negative read authorizes a retry. Page using --after with the
last attempt ID. Apply confirms independently per attempt.

Resolve expects an array of up to 1,000 decisions (1 MiB total), each with
token (attempt UUID), accepted (JSON boolean) and reference (opaque receipt
or ticket). Verify the provider and ensure the old worker stopped before a
negative decision. False may authorize another attempt. Apply is atomic
across the file. A stale token or duplicate aborts the batch.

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
when mixing relays. Sent and delivered confirm acceptance, complained and
bounced place blocks, deferred records a soft bounce. Only pass permanent
bounces through the resolver. Retry an early callback when the worker has
finished. Test with synthetic signals before enabling real traffic.

## Compatibility

See the [supported entry points](providers.md) for the application contract.
Migration 0008 adds account counters. The optional bridge uses Anymail 15.
Tests cover simulated providers and local SMTP. Live ESP and HubSpot
accounts remain unverified. The package has no required Rooms dependencies.

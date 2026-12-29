# Provider contract v1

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

## Upgrades

Stop workers, back up the database, run python manage.py migrate and restart
all processes with identical settings. Migration 0008 preserves pending work,
leases and existing next-available times. Downgrading loses the new counts.
Back up before downgrading, drain claims first and allow a full rate window
before resuming. Existing planner and worker imports remain supported.
Changes to v1 require a documented transition and a compatibility test.

## Recovery benchmark

Run MAILROOM_BATCH=1000 bash postgres.sh with the trial requirements and
Podman. On PostgreSQL 16 locally the run took 48.7 seconds for 1,000 plans
and 3,000 attempts. Two waves of definite temporary failures preceded
1,000 unique acceptances. The worker used a simulated clock for retry delays
and a local fake receiver. This measures database and worker work for one
account with one worker. It cannot predict live provider throughput.

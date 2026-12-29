# Can Mailroom recover a delivery after the worker loses the reply?

**29 December 2026 · Decision: prepare a single-tenant pilot.** The strongest
candidate is a maintenance dispatch where a duplicate call-out costs money,
the recipient system can provide a receipt, and a named operator can investigate
missing evidence. Start with one destination and a reversible business action.
Defer general release pending [pilot evidence](ROADMAP.md#during-the-pilot).

## What changed

A worker can disappear after the provider acts but before the application
learns the message ID. Retrying immediately risks a second dispatch. Doing
nothing risks a missed job. Mailroom records the attempt first, holds it
when the lease expires, and lets a matching receipt settle it. If the
provider cannot prove what happened, someone still has to investigate.

In [the live Postmark rehearsal](https://github.com/vvangelovski/mailroom/actions/runs/52558785650/job/162621643537),
the relay on AWS Lambda and DynamoDB supplied the missing ID. The harness
discarded the submission response, killed the worker and advanced the lease
deadline. After restart it checked for a hold, retrieved the authenticated
callback, checked Postmark's records and applied the callback twice.
One attempt produced one receipt without a resend or operator decision.

| Evidence | Observed result | Limit |
| --- | --- | --- |
| [Live recovery](verification/RECOVERY.md#recorded-aws-run) | 1 submission, 1 provider match, 2 polls, 6 provider reads | One sandbox message. No production inbox or latency guarantee. |
| [Four inspections](verification/README.md#recorded-sandbox-run) | 5 of 12 deliveries initially unknown, all 5 confirmed | The harness retained IDs. The signed webhook receiver was local. |
| [Offline fault suite](verification/README.md#reproduce-offline) | 14 of 42 initially unknown, 9 resolved automatically, 5 held, 0 duplicates or false acceptances | Deliberately injected faults. Two holds had effects and three did not. |
| [Queue drain](verification/EVALUATION.md#queue-size-and-cost) | 100,000 deliveries at 266.58/s, about 13 SQL statements each | SQLite, one worker, local sink, schema 0009. Excludes planning and network time. |

The live run used the recovery workflow on main after [PR #11](https://github.com/vvangelovski/mailroom/pull/11).
The queue and comparison results describe local milestone work. The live
rehearsal did not exercise the M24–M30 application changes as a release build.

## When the extra machinery pays for itself

[Seven scripted faults per strategy](verification/EVALUATION.md#local-results)
exposed a trade-off. With a receiver that applied every write, the retrying
outbox and Celery each produced four duplicate effects. Mailroom produced
none, but held two cases. One intended effect was missing and one had already
happened. Mailroom used 525 SQL statements versus 223 for the outbox and 203
for Celery in the measured thread. Celery used an in-memory broker.

| If your application needs… | Start with… | Verify before adopting |
| --- | --- | --- |
| A best-effort cache refresh | Django on_commit | A missed refresh repairs itself. |
| Reliable delivery to an idempotent endpoint | A transactional outbox or an existing queue with durable publication | The receiver retains the same key across the full retry window. With perfect deduplication both retry strategies achieved 7 of 7 effects without duplicates. |
| Separate outcomes for dispatch, CRM and email | [Mailroom](docs/use-cases.md#plan-an-inspection) | Each destination has a stable identity and a documented way to resolve uncertainty. |
| An irreversible action without a receipt or lookup | Keep a human approval step | Agree on a safe response to uncertainty before automating. |

For the pilot, compare costs **per 1,000 intended deliveries** using historical
data or a synthetic baseline. Multiply avoided duplicate and missed actions
by their respective costs, then subtract extra provider reads, storage,
worker time and review minutes at the team's actual rates. Count unresolved
outcomes separately. A positive estimate that assumes every hold is harmless
is insufficient. Never double-send live actions to build a control group.

## Where to improve next

The [M31–M35 results](verification/BENCHMARKS.md) now cover the standalone
approval fixture, inspection API, tenant scheduling and SQLite restore.
The [roadmap](ROADMAP.md#milestones-31-to-35--verification-and-operations)
separates local evidence from remaining validation. The next engineering
priority is reducing SQL per recovered delivery while preserving hold and
duplicate outcomes. Use the following acceptance criteria when evaluating
the new checks in a pilot.

| Priority | Change | Evidence required |
| --- | --- | --- |
| 1 · Diagnose provider reads | Record the failing operation, elapsed time, retry count and remaining budget without raw payloads. Bound retries on safe reads. | Reproduce the [lost-reply timeout](https://github.com/vvangelovski/mailroom/actions/runs/52551634260/job/162612172995) with a delayed Postmark detail response and an independent HubSpot timeout. Assert no second write and a hold on exhausted evidence. |
| 2 · Reduce setup failures | Add a zero-send preflight for webhook metadata, reservation, read and cleanup. Distinguish denied access from an occupied slot. | Missing URL, wrong key, wrong stream and a busy reservation each produce a distinct diagnosis with zero sends. A successful preflight still needs a real callback test. |
| 3 · Test evidence isolation | Exercise the deployed relay with synthetic stale, conflicting, duplicate and wrong-tenant evidence in a separate test slot. | No unrelated attempt changes state. A matching replay yields one receipt. Document application expiry separately from physical cleanup. |
| 4 · Measure operational cost | Repeat the comparison on PostgreSQL with concurrent workers, a durable broker, mixed tenants and slow receivers. Include a procurement approval alongside maintenance. | Publish per-tenant wait percentiles, lock contention, SQL, provider reads, duplicates, misses and operator minutes on the same workload and schema. |
| 5 · Rehearse restoration | Restore a real backup into an isolated pilot environment and quarantine uncertain work. | An operator can account for every restored attempt before workers resume. No previously accepted effect is silently replayed. |

## Pilot decision record

Record the application revision, database, receiver contract, retry window,
tenant, observation dates and responsible operator. Agree on a maximum hold
age and available review minutes before starting. For each destination report
intended deliveries, writes, reads, verified effects, duplicates, misses,
unknowns, automated resolutions, remaining holds and oldest hold age.
Use [operational metrics](docs/operations.md#bounded-observation-and-workload)
and the receiver's independent journal. Missing evidence stays unknown.

Stop expansion on an unexplained duplicate, silent loss, false confirmation,
tenant leak or an unmanageable review backlog. Suspend new submissions for the
affected route, preserve evidence, and [investigate existing attempts](docs/use-cases.md#investigate-a-missing-reply)
before switching paths. Never replay a held delivery just because the pilot ended.

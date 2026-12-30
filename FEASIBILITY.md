# Can Mailroom recover a delivery after the worker loses the reply?

**30 December 2026 · M75 decision · Proceed to a supervised rehearsal for one tenant.** The strongest
candidate is a maintenance dispatch where a duplicate call-out costs money,
the recipient system can provide a receipt, and a named operator can investigate
missing evidence. Start with one destination and a reversible business action.
Defer general release pending [pilot evidence](ROADMAP.md#during-the-pilot).

## M75 assessment

Use Mailroom for a costly dispatch when a trusted receipt or a trained
operator can settle a missing response. For a supplier with durable
deduplication, start with a retrying outbox. In the [five-strategy comparison](verification/BENCHMARKS.md#m75-comparison),
the outbox, Celery and django-tasks all completed the seven cases without
duplicates under that receiver contract. Without deduplication they each
created four extra effects. Mailroom held two cases and missed one effect
on each workload. Human investigation remains a real operating cost.

The SQLite sustained test improved from 308 to 833 deliveries/s, clearing
the 2× goal. Inspection SQL fell 16.5% and approval SQL fell 20.7% across
seven cases. Both miss the 50% goal. Bulk planning helps imports, while
the individual approval path still costs 330 statements versus 105 for
the outbox. Choose based on duplicate harm and evidence availability.

Keep the public beta pending. The [distribution rehearsal](docs/release.md)
uses a clean Django environment. The new PostgreSQL writes, dedicated AWS
lost-reply probe, human operator timing and independent adoption still
need external evidence. See the [pilot criteria](ROADMAP.md#during-the-pilot).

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

[Seven scripted faults per strategy](verification/BENCHMARKS.md#results-without-receiver-deduplication)
exposed a trade-off. With a receiver that applied every write, the retrying
outbox and Celery each produced four duplicate effects. Mailroom produced
none, but held two cases. One intended effect was missing and one had already
happened. At M45 Mailroom used 521 SQL statements versus 223 for the outbox and 203
for Celery in the measured thread. Celery used a filesystem transport and in-memory results.

The [1,000-job drain](verification/BENCHMARKS.md#worker-cost-before-and-after)
supports batching independent machine requests. Median throughput reached
1,458 deliveries/s with a local batch sink versus 312 individually. The
single-event latency target remains open. Measure PostgreSQL contention,
network overhead and the operator burden before expanding the pilot.
[Optional AWS adapters](docs/aws.md) passed simulated contracts. The live
Postmark relay evidence above does not establish SES, SQS or bus delivery.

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

## M50 readiness

**Proceed with a supervised rehearsal. Keep expansion blocked.** In three
[local runs](verification/BENCHMARKS.md#m46-to-m50-follow-up), a worker
given a tenant and delivery ID reduced median wake-up time by 31%. The
existing queue scanner remains necessary for retries and lease expiry.
The maintenance and standalone procurement comparison retained the same
delivery outcomes. No new PostgreSQL or live AWS throughput claim follows
from these measurements.

The [1,000-delivery exercise](docs/pilot.md) left one case unconfirmed.
The harness knew an effect occurred, but the operator lacked evidence.
The readiness check correctly refused to treat that hold as a success.
No production deliveries or human operator timings are represented here.
Before expanding, require a reconciled live cohort and an operator review
of actual costs. Keep AWS evidence separate from a pilot using other providers.

## M45 feasibility review

Start with one maintenance dispatch to a receiver that can prove whether
it acted. A second call-out is costly and an operator can verify an
uncertain dispatch. Keep the existing path available for new events during
rollback. For procurement, first ask whether the supplier persists the
approval key atomically with its order. If so, use the simpler outbox unless
separate destination histories justify the extra work. Do not automate
irreversible purchases while missing evidence could lead to a second order.

### What the measurements support

The [comparison](verification/BENCHMARKS.md) ran 112 combinations three
times. Without receiver deduplication, each seven-case workload produced
four extra effects for the retrying outbox and Celery. Mailroom avoided
those duplicates, but held two attempts, one with an effect and one without.
A blanket resend would duplicate one. Ignoring both would miss the other.
These are deliberately selected failures, so their frequencies cannot
predict staffing costs or production failure rates.

| Decision | Evidence | Implication |
| --- | --- | --- |
| Run individual dispatches | Inspection SQL fell from 525 to 521 and approval SQL from 420 to 416 across seven cases. Successful case latency did not improve. | Profile cold account setup and the transaction boundary before adding another provider. |
| Batch independent machine work | The local sink drained 1,000 jobs at 1,458/s versus 312/s individually. | Test partial failures at realistic network latency. Keep recipient checks individual. |
| Share workers | Fair scheduling cut quiet-tenant p95 from 653 to 119 ms while busy-tenant p95 rose from 560 to 625 ms on SQLite. | Agree on wait budgets for both tenants and repeat with concurrent PostgreSQL workers. |
| Adopt AWS | One live Postmark recovery used Lambda and DynamoDB. The new SES, SQS and EventBridge probe has simulated evidence. | Keep AWS optional. Require live readback and authenticated feedback before using those destinations. |

### What would change the decision

1. **Before live traffic**, run the [recovery drill](ROADMAP.md#before-the-first-pilot)
   with a named operator. Include a missing receipt, a lost response and a
   stale callback. Verify the operator can distinguish a confirmed effect
   from an unresolved hold after restart and restore.
2. **For the first 1,000 intended deliveries**, reconcile each intent against
   an independent receiver record. Report missing evidence separately.
   Stop on a duplicate, silent loss, false confirmation or tenant mismatch.
   Compare time to resolution and total review minutes with an agreed budget.
   A clean first sample justifies further observation, not a reliability guarantee.
3. **Before expansion**, repeat procurement with the actual supplier contract.
   The standalone fixture covers approval and repeated commands. It cannot
   establish downstream idempotency. Compare the measured net benefit with
   the simpler outbox and publish the result even if the outbox wins.

Prioritize the operator rehearsal, cold-path latency and independent
provider implementation over further integration breadth. Keep general
release gated on the [release checklist](ROADMAP.md#before-publishing-01).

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

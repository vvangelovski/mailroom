# Which delivery policy fits an inspection or a purchase approval?

Choose based on the receiver contract. If a supplier deduplicates the same
key throughout your retry window, the retrying outbox completed every
scripted case with less SQL than Mailroom. If a duplicate call-out costs
money and the receiver offers a trustworthy receipt, Mailroom can hold
uncertain work and check the receipt before anyone repeats the action.

## M75 comparison

30 December 2026. [Three-run SQLite scorecard](scorecard-m75-sqlite.json)
on Python 3.12.9, Django 5.2.20, schema 0012, Celery 5.7.0 and django-tasks
0.12.0. Use the [reproduction instructions](#reproduce-the-comparison) below. Each run
contains 140 comparison cells covering two applications, five strategies,
seven scenarios and two receiver policies. The remaining 18 checks cover
worker behavior, recovery, provider contracts and throughput.

### Receiver applies every write

Each row summarizes seven cases per application. SQL is the median total
on the caller thread. Times are medians over 21 cases including harness
work. All rows had zero false acceptances. Every strategy had the same
effect counts on both applications.

| Strategy | Extra effects | Missing effects | Inspection SQL / ms | Approval SQL / ms |
| --- | ---: | ---: | ---: | ---: |
| Django on_commit | 0 | 2 | 204 / 4.56 | 85 / 1.10 |
| Retrying outbox | 4 | 0 | 223 / 5.22 | 105 / 1.55 |
| Celery solo | 4 | 0 | 203 / 41.86 | 98 / 37.63 |
| django-tasks immediate | 4 | 0 | 203 / 4.88 | 98 / 1.50 |
| Mailroom with receipts | 0 | 1 | 435 / 9.44 | 330 / 6.29 |

The immediate backend runs inline at commit. The harness retries once on
the modeled faults. That policy belongs to this fixture. This is the
django-tasks package on Django 5.2, not a distributed Django 6 task worker.
A [separate Django 6.0.11 run](scorecard-m75-django6.json) used the native
django.tasks immediate backend. All 158 checks passed. Without receiver
deduplication, native Tasks produced four extra effects on each workload,
with 203 inspection queries and 98 approval queries. Mailroom retained two
holds with zero extra effects. This single run is excluded from the 5.2
medians. To repeat, use a separate lab environment with Django 6.0.11
after installing dependencies and a fresh reports directory. The scorecard
rejects mixing the two task APIs.

Celery uses a local filesystem broker and polling. Do not rank production
brokers from these timings. The procurement fixture is a standalone finance
approval with repeated submission. No private Flowroom, live supplier,
DBOS, Temporal or hosted email service participated in this comparison.

Mailroom issued eight writes and six evidence reads per seven cases. Two
attempts remained held. The superseded case had an effect, the no-write
case did not. With perfect receiver deduplication all three retry strategies
achieved seven effects without duplicates. They are the simpler choice
when the recipient retains the same key throughout the retry window.

### Worker and planning costs

| Local test | M50 | M75 |
| --- | ---: | ---: |
| Sustained deliveries/s, 12 waves | 307.87 | 832.59 |
| Single drain deliveries/s, 1,000 jobs | 319.85 | 776.88 |
| Batch drain deliveries/s, 1,000 jobs | 1,496.39 | 1,669.72 |
| Scan p50 / p95 ms | 3.125 / 7.466 | 1.369 / 1.463 |
| Targeted p50 / p95 ms | 2.147 / 4.640 | 1.159 / 1.232 |
| Scan / targeted SQL calls per delivery | 11 / 9 | 10 / 9 |
| Inspection / approval SQL across seven cases | 521 / 416 | 435 / 330 |

These are separate local runs under variable host load. The SQLite scanner
uses the pending-order index and the worker reserves an account with one
conditional write. The PostgreSQL completion query groups lease validation,
account release and attempt recording. Only SQLite has new measured results.
The 2× sustained throughput goal was met here. Neither workflow met the
50% SQL reduction goal for individual events.

In a separate 200-event planning trial, individual calls took 145.29 ms
and 600 SQL calls versus 12.59 ms and 10 calls in one group. The batch
shares a transaction. Do not extrapolate this gain to isolated requests.
The regression suite enforces SQL ceilings of 600 and 20 respectively,
plus 10 scan and 9 targeted calls on SQLite, 8 and 7 on PostgreSQL.
Wall time is reported without hard thresholds on shared runners. Reports
include planning, worker latency, per-worker counts and evidence checks.

## Earlier measurements

The sections below retain the original M45 and M50 baselines. The current
harness adds the immediate backend and planning budgets. Use the M50
checkout to reproduce the older four-strategy format.

## What was tested

29 December 2026. Python 3.12.9, Django 5.2.20, SQLite, Mailroom schema
0010, Celery 5.7.0. Three runs of 112 cells each. The [scorecard](scorecard-sqlite.json)
contains both receiver policies. Each cell starts with a fresh database
state and a synthetic receiver journal outside the business transaction.

- **Maintenance** uses the Roomkit inspection API with the simple dispatcher
  and a repeated authenticated command. The local checkout was at
  `44c6603e003e60ca527fe380ac707e4fc4a065db`. CI pins the
  [maintenance dependency](README.md#reproduce-offline) separately.
- **Procurement** uses a [standalone Django fixture](procurement/models.py)
  for a low-risk €3,000 purchase. Finance claims it, approves it and submits
  the same approval command again. A unique approval record gates one
  supplier notice. Submission and claim happen before measurement. This
  measures the approval boundary. The private Flowroom application was
  unavailable for the recorded runs.
- Each strategy faces success, throttling, lost reply, worker interruption,
  delayed evidence, superseded evidence and a timeout before writing. The
  [fault definitions](EVALUATION.md#method-and-limitations) model policies.
  Celery uses a solo worker, a temporary filesystem transport and in-memory
  results. A scripted interruption triggers one retry. Broker failover,
  actual broker redelivery and distributed execution are outside this test.

## Results without receiver deduplication

Counts per seven cases were identical across runs. SQL is the median
seven-case total on the calling thread. Time is the median across 21 cases
per row and includes the harness, polling and verification. Celery polling
alone can add tens of milliseconds. Do not infer production latency rankings.

| Workload | Strategy | Writes | Reads | Extra effects | Missing | Effect without ack | SQL | Median ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Inspection | Django on_commit | 7 | 0 | 0 | 2 | 4 | 204 | 5.48 |
| Inspection | Event outbox | 13 | 0 | 4 | 0 | 0 | 223 | 6.03 |
| Inspection | Celery | 13 | 0 | 4 | 0 | 0 | 203 | 38.02 |
| Inspection | Mailroom | 8 | 6 | 0 | 1 | 1 | 521 | 17.76 |
| Approval | Django on_commit | 7 | 0 | 0 | 2 | 4 | 85 | 1.33 |
| Approval | Event outbox | 13 | 0 | 4 | 0 | 0 | 105 | 1.91 |
| Approval | Celery | 13 | 0 | 4 | 0 | 0 | 98 | 33.81 |
| Approval | Mailroom | 8 | 6 | 0 | 1 | 1 | 416 | 13.93 |

An extra effect counts each application beyond the first. Missing means
the receiver never acted by the end of the case. Every strategy recorded
zero false acceptances. Mailroom held the no-write and superseded cases.
The latter already had a remote effect. Repeating both would risk a duplicate.

**Deduplication control.** With perfect receiver key retention the outbox
and Celery each achieved seven effects without duplicates in 13 calls on
each workload. Mailroom still held two. The next optimization target is
per-attempt database cost, especially on approval workflows. Compare again
after changing SQL and require the same effect counts before accepting gains.

## Mixed tenants

A separate worker experiment queues 90 jobs for a busy tenant before 10
for a quiet one. A local sender sleeps 3 ms per call. Times start at drain
start and end when the sender starts. Values are medians of the three runs'
nearest-rank percentiles. With ten quiet samples, p95 is the last sample.

| Policy | Quiet p50 / p95 ms | Busy p50 / p95 ms | Deliveries/s |
| --- | ---: | ---: | ---: |
| FIFO | 620.78 / 653.31 | 288.19 / 560.04 | 151.70 |
| Fair | 56.49 / 119.44 | 350.47 / 625.41 | 151.82 |

Use `mailroom_work --fair` when a small tenant cannot wait behind another
tenant's backlog. Here quiet p95 fell 82% while busy p95 rose 11.7%. Small
throughput differences may be noise. SQLite uses one worker. PostgreSQL
uses four synchronized connections and checks 100 distinct claims, attempts
and acceptances. No PostgreSQL timings are claimed here.

## Worker cost before and after

Three local SQLite drains per mode used the same maintenance seed, 1,000
distinct delivery keys and a no-delay sink. The single worker ran first.
The batch path used 100 calls of ten and a separate clean queue. The harness
checks 1,000 accepted deliveries, distinct effects and recorded attempts.
SQL counts include transaction statements seen by Django's execution wrapper.
The per-mode JSON reports break them down by statement type. SQLite can reuse
pages between tests, so compare timings and calls, not file growth across modes.

| Worker | Median SQL calls | Median deliveries/s | Relative to baseline |
| --- | ---: | ---: | ---: |
| Before M36 at a8cc5e9 | 13,007 | 287.83 | 1.00× |
| Single delivery | 10,009 | 311.96 | 1.08× |
| [Native batches](../docs/providers.md#native-batches) | 1,203 | 1,458.49 | 5.07× |

Only batches cleared the targets of 40% fewer statements and twice the
throughput. The single path saved 23% of calls on a warm queue. Across
seven isolated cases it saved four calls per workload, from 525 to 521
and 420 to 416. Cold account creation and the business transaction remain
expensive. The median successful case without receiver deduplication went
from 14.67 to 15.30 ms for inspections and 11.79 to 11.80 ms for approvals.
Three observations per workload give no evidence of a 35% latency gain.

These drains isolate queue overhead. The comparison above uses individual
operations on every strategy. It does not compare batch throughput against
Celery, model AWS round trips or predict production capacity. See the
[scale methodology](EVALUATION.md#queue-size-and-cost).

## Restore drill

The [drill](restore.py) backs up the entire disposable lab database with
one accepted and two pending jobs. It sends one pending job, restores the
older snapshot while paused, and verifies that the post-snapshot attempt
has disappeared but the business event remains. It quarantines both pending
jobs, repeats quarantine to verify idempotence, and checks that resuming a
worker sends nothing. The exhaustive independent journal confirms the
completed action and proves the other was never sent. Only that job runs.

Each SQLite run restored a 376,832-byte backup, passed the database integrity
check and ended with three unique effects and zero duplicates. The review
was scripted. This is no estimate of operator time or recovery time for a
production database. Follow the [operator procedure](../docs/lifecycle.md)
for real incidents. A negative lookup alone cannot authorize a resend.

## Reproduce the comparison

Install the [lab prerequisites](README.md#reproduce-offline) first. From
the checkout, use a new directory per run so a partial result cannot reuse
old files. The scorecard rejects missing cells and inconsistent outcomes.

```sh
set -eu
python -m pip install -r verification/comparison-requirements.txt
reports=$(mktemp -d)
for n in 1 2 3; do
    mkdir "$reports/$n"
    MAILROOM_REPORTS="$reports/$n" MAILROOM_SCALE=1000 sh verification/evaluation.sh
done
python -m verification.scorecard "$reports/1" "$reports/2" "$reports/3"
```

For the private lab, export PROCUREMENT as the absolute directory containing
`flowroom/` and `decisionroom.py` before running. Supply `--procurement flowroom`
to the scorecard. The integration calls the original submit, claim and approve
operations and checks the approval event. Keep the private source out of Git.

For PostgreSQL set LAB_POSTGRES=1 with PGHOST, PGUSER, PGPASSWORD and any
nondefault PGPORT pointing to an isolated test service. Install psycopg
and matching PostgreSQL client tools. Pass `--database postgresql` to the
scorecard. Django creates test_maintenance. The drill uses pg_dump and
pg_restore into a fresh randomly named database, then drops only that clone.
The account needs database creation permission. The CI artifact
`delivery-evaluation` contains the comparison, contention, crash, scale and
restore reports. No live provider credentials are needed.

## M46 to M50 follow-up

30 December 2026, SQLite, schema 0011. [Three-run scorecard](scorecard-m50-sqlite.json).
Use the same reproduction commands above. The earlier tables retain their
M45 measurements. The 112 comparison cells per run retained their outcome
counts and the same seven-case SQL totals for both workloads.

| Registered worker on a warm account | Statements per call | p50 ms | p95 ms | p99 ms |
| --- | ---: | ---: | ---: | ---: |
| Scan with limit one | 11 | 3.125 | 7.466 | 9.129 |
| Wake one tenant and ID | 9 | 2.147 | 4.640 | 5.791 |

Each run interleaves 100 calls per mode in alternating pairs with one due
job and no provider delay. Values are medians of three per-run percentiles.
Timing excludes planning, ID discovery and network time. The targeted path
skips the global expiry sweep. Its 31% p50 improvement falls short of the
35% goal and does not imply a comparable end-to-end improvement.

The [sustained test](throughput.py) used eight tenant accounts and four
successive waves of 500 jobs. Median throughput across 12 waves was 307.87/s.
Every run checked 2,000 distinct effects, accepted attempts and released
windows. SQLite used one worker. The PostgreSQL CI variant uses four
synchronized workers and records per-worker counts. Collect its reports
before making concurrency claims.

The [operator rehearsal](../docs/pilot.md#rehearse-an-outage) took a median
8.18 ms for scripted review, including preview and application. It logged
two decisions per 1,000 deliveries and intentionally retained one hold.
This reflects the chosen fault mix. Human staffing needs remain unmeasured.
The delivery-evaluation artifact includes wakeup, sustained and rehearsal
JSON reports for each database.

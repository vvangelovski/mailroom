# Which delivery policy fits an inspection or a purchase approval?

Choose based on the receiver contract. If a supplier deduplicates the same
key throughout your retry window, the retrying outbox completed every
scripted case with less SQL than Mailroom. If a duplicate call-out costs
money and the receiver offers a trustworthy receipt, Mailroom can hold
uncertain work and check the receipt before anyone repeats the action.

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
| Inspection | Django on_commit | 7 | 0 | 0 | 2 | 4 | 204 | 6.36 |
| Inspection | Event outbox | 13 | 0 | 4 | 0 | 0 | 223 | 6.79 |
| Inspection | Celery | 13 | 0 | 4 | 0 | 0 | 203 | 42.47 |
| Inspection | Mailroom | 8 | 6 | 0 | 1 | 1 | 525 | 17.93 |
| Approval | Django on_commit | 7 | 0 | 0 | 2 | 4 | 85 | 1.49 |
| Approval | Event outbox | 13 | 0 | 4 | 0 | 0 | 105 | 2.16 |
| Approval | Celery | 13 | 0 | 4 | 0 | 0 | 98 | 38.17 |
| Approval | Mailroom | 8 | 6 | 0 | 1 | 1 | 420 | 14.55 |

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
| FIFO | 732.57 / 766.69 | 348.46 / 669.12 | 129.55 |
| Fair | 66.66 / 139.33 | 392.43 / 705.72 | 134.89 |

Use `mailroom_work --fair` when a small tenant cannot wait behind another
tenant's backlog. Here quiet p95 fell 82% while busy p95 rose 5.5%. Small
throughput differences may be noise. SQLite uses one worker. PostgreSQL
uses four synchronized connections and checks 100 distinct claims, attempts
and acceptances. No PostgreSQL timings are claimed here.

The separate 1,000-delivery inspection drain used a local sink without an
artificial delay. It recorded 242.87, 247.77 and 206.39 deliveries/s. See
[scale methodology](EVALUATION.md#queue-size-and-cost) before extrapolating.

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

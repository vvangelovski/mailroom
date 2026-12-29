# Delivery strategy evaluation

Use the [maintenance lab](README.md#reproduce-offline) and its pinned
dependencies. The evaluation uses a local worker, synthetic tenants and
an isolated database. It does not use Postmark, HubSpot or Cloudflare accounts.

```sh
python -m pip install -r verification/comparison-requirements.txt
export MAILROOM_REPORTS="$(mktemp -d)"
MAILROOM_SCALE=1000 sh verification/evaluation.sh ../django-roomkit
```

Set MAILROOM_SCALE to 10000 or 100000 for a full single-worker drain.
Repeat in a fresh directory to retain each set of reports. On an isolated
PostgreSQL service use LAB_POSTGRES=1 and the standard PG connection
environment. Django needs permission to create a test database. CI requests
1,000 deliveries per database and publishes the delivery-evaluation artifact.
The ordinary maintenance run still covers all three command dispatchers.
This additional suite fixes the dispatcher to simple to isolate the queue.

The current runner adds the [procurement comparison, contention and restore
drills](BENCHMARKS.md). Celery now uses a temporary file spool. The historical
M29 numbers below used the in-memory transport.

## Which delivery strategy fits?

For a remote service that reliably deduplicates the same key across the
whole retry window, the simple retrying outbox worked well in this lab.
For a non-idempotent operation where a duplicate is expensive, Mailroom
traded automatic completion for explicit holds and receipt checks. A
callback alone is a reasonable candidate when losing the notification
has little consequence and reconciliation is unnecessary.

### Local results

Python 3.12, Django 5.2.20, SQLite and Celery 5.7.0. Each row aggregates
seven independent inspections with a receiver that applies every request
that reaches its write step. These are deliberately selected faults with
one run per cell. They do not estimate production incident rates.

| Strategy | Write calls | Read calls | Duplicate effects | Missing effects | Effects without local acknowledgement | SQL statements |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Django on_commit | 7 | 0 | 0 | 2 | 4 | 204 |
| Event outbox | 13 | 0 | 4 | 0 | 0 | 223 |
| Celery with one retry | 13 | 0 | 4 | 0 | 0 | 203 |
| Mailroom with receipts | 8 | 6 | 0 | 1 | 1 | 525 |

All four strategies recorded zero false acceptances. Mailroom held the
no-write and superseded cases. The first had no effect, the second had
one effect but no matching receipt. A hold needs independent investigation.

**Deduplication control.** Repeat all 28 cells with a receiver that applies
each key at most once. The outbox and Celery both reach seven intended
effects with zero duplicates. Their 13 write calls remain. Callback and
Mailroom outcomes are unchanged. This control assumes perfect key retention.

### Method and limitations

Each case submits an inspection command twice with the same identity and
verifies a single business event. Cases cover success, throttling, a lost
response, a simulated crash after writing, delayed evidence, superseded
evidence and a timeout before writing. The receiver journal is outside the
database transaction. Missing means no effect when the run ended. Duplicates
count effects beyond the first. An unacknowledged effect is a write without
local acceptance. SQL counts cover the calling thread, including command
submission and verification. They exclude broker internals.

- The callback runs after commit with no retry.
- The transactional Event outbox polls twice, recording a Notice on success.
- Celery uses a real solo worker with the in-memory broker and result backend.
  An on-commit publisher queues the event. A retryable failure or scripted
  worker stop causes one immediate retry. The caller records a Notice after
  the result. This does not test durable broker recovery or process death.
- Mailroom uses the receipt adapter, bounded worker calls and observation.
  The harness advances the deadline for throttling and lease loss. It
  provides a receipt only when the provider can prove the original effect.

These compare policies as well as implementations. The outbox and Celery
examples could be extended with receipt handling. The comparison is not a
broker throughput ranking. Case timings include test instrumentation,
polling and local scheduling. See [comparison.py](comparison.py) and
[the pinned lab](https://github.com/vvangelovski/django-roomkit/blob/219a6588b1455762732489cac483fb8066a096af/examples/maintenance/jobs/delivery_benchmark.py).

## Worker interruption and concurrency

[Crash tests](crashes.py) terminate a disposable process with no Python
cleanup. A transaction interrupted before claim commit leaves work ready.
A committed claim without a send, a lost acknowledgement after acceptance
and a rolled-back finish all become held after lease expiry. A committed
finish survives restart. Closing the database connection between acceptance
and completion exercises automatic reconnect. The parent advances time by
61 seconds and runs two recovery passes. Reports separate child and restart
SQL counts. The simulated receiver records delivery IDs before exit.

[Concurrency tests](../trial/test_resilience.py) also inject a database
write error after an external effect. PostgreSQL exercises conflicting
operator decisions and feedback racing an operator. Existing worker and
cancellation tests exercise concurrent claims. SQLite runs a single worker.
The fairness case submits 100 jobs for one tenant and one for another.
Two one-slot fair batches must reach the quiet tenant on the second claim.

## Queue size and cost

The [scale test](scale.py) creates one inspection through the real API,
then bulk loads distinct delivery targets under its plan. It tests the
production dispatcher against a local sink, excludes fixture creation from
drain time and verifies one distinct key, one attempt and one accepted
delivery per target. This isolates queue cost from network and planning.
The byte counts measure the entire disposable database, including indexes.

| SQLite queue | Drain seconds | Deliveries/s | SQL statements | Queued bytes | Final bytes |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 10,000 | 36.805 | 271.70 | 130,007 | 2,813,952 | 4,562,944 |
| 100,000 | 375.126 | 266.58 | 1,300,007 | 25,505,792 | 44,728,320 |

These M26 measurements used the 0009 schema before the restore audit
migration, with an initial database of 352,256 bytes. A follow-up 10,000
run on 0010 under concurrent test load took 42.821 seconds and 130,007
statements, ending at 4,833,280 bytes. Do not attribute timing differences
to the migration. Retest with representative tenant counts, blocked
accounts, payload sizes and provider latency before sizing a deployment.

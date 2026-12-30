# Rehearse one destination before expanding

Use one maintenance tenant, one dispatch account and a named operator.
Keep procurement approvals in simulation until the supplier can demonstrate
what happens when it receives the same order twice. This guide separates
worker speed, evidence of delivery and human review cost.

## Upgrade and wake one delivery

Run `python manage.py migrate mailroom` before starting new workers.
[Follow the schema 0012 rollout procedure](release.md#upgrade-from-schema-0011).
Migration 0011 adds a partial index on due time and ID for ready and retry
rows on databases supporting partial indexes. Plan a maintenance window for
an existing large table. This is an ordinary index build and can block writes.
Check index use with the actual workload before attributing PostgreSQL gains
to it. To roll back, stop issuing targeted calls and use the previous
worker. Keep the index for the current SQLite scanner and preserve all 0012 audit records.

If a committed inspection creates a single urgent dispatch and your
application already knows its delivery ID, run this in a worker after commit.

```python
from mailroom.api import work

result = work(tenant="north", delivery_id=delivery_id)
```

Authorize the tenant before queueing the wake-up. For asynchronous dispatch,
use Django's transaction.on_commit to submit just the tenant and ID to the
worker. A synchronous on_commit callback adds provider time to the request.
The durable delivery must be written in the original business transaction.

A targeted call attempts at most one job. It can bypass earlier pending
jobs, so use the normal worker for ordered streams. Deadlines, account
limits, suppression, pause and attempt fencing still apply. A stale ID,
tenant mismatch, locked or unavailable job can return only an expired count
of zero. That does not establish acceptance. **Keep a regular worker running**
for missed wake-ups, retries, fairness and expired leases. Never resend on
the basis of a missing wake-up response.

## Rehearse an outage

Run the [evaluation suite](../verification/BENCHMARKS.md) before live use.
The [scripted rehearsal](../verification/rehearsal.py) starts 1,000
deliveries and deliberately loses three responses.

| Independent evidence | Decision | Expected result |
| --- | --- | --- |
| Receiver journal proves acceptance | Confirm the attempt | No new submission |
| Exhaustive journal proves no write | Record a negative decision | One retry |
| Journal partition unavailable | Leave the hold in place | Expansion blocked |

Preview both supported decisions, check that no state changed, then apply
them under a named operator with references. A normal lookup miss is
insufficient proof of absence. Follow the [operator guide](operations.md)
and [restore drill](lifecycle.md). Time actual investigation separately.
The simulation measures database work and supplies no human effort estimate.

## Evaluate the first cohort

Before starting, agree on a total review budget and maximum current hold
age. Freeze a JSON array of distinct opaque IDs for every intended delivery
in the observation period. Generate it from the business source so that
missing Mailroom rows cannot disappear from the denominator. Keep source
records and personal data outside the repository.

At the review cutoff, join those IDs to Mailroom and the independently
verified receiver journal. Provide exactly one row per ID. For a missing
delivery row, use state `missing`. Other supported states are `accepted`,
`unknown` and `failed`. Finish processing pending work before evaluation.

```json
[
  {"id":"inspection-01","state":"accepted","effects":1,"decisions":1,"review_seconds":92,"hold_seconds":0,"scope_verified":true},
  {"id":"inspection-02","state":"unknown","effects":null,"decisions":0,"review_seconds":40,"hold_seconds":300,"scope_verified":true}
]
```

Use integer counts and whole seconds. A null effect count means unknown.
Zero requires independent evidence of absence. Count actual business
effects, including duplicates. Set scope_verified only after matching
tenant, account and delivery identity. Record time spent even when a
review ends without a decision. Only current holds have a nonzero age.

```sh
python -m verification.pilot manifest.json records.json \
  --budget-seconds 3600 --max-age-seconds 1800
```

The command defaults to simulation. The example budgets are illustrative.
Use `--live-evidence` only for independently reviewed pilot data. The
command cannot establish evidence provenance. It prints aggregate counts
without IDs and returns failure for simulations, invalid input, fewer than
1,000 intents, unverified scopes or effects, unresolved work, missing or
duplicate effects, false acceptances and exceeded budgets.

A clean result qualifies the cohort for human review. It never authorizes
deployment. Compare provider calls, SQL cost and actual review effort with
the [outbox baseline](../FEASIBILITY.md). Stop immediately on an unexplained
duplicate, loss, false confirmation or scope violation. Pause the affected
path, preserve evidence and resolve in-flight attempts before routing new
events elsewhere. Never send the same live action through both paths.

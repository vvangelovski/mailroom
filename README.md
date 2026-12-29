<img src="icon.svg" width="80" height="80" alt="Mailroom logo">

# Mailroom

An experiment in handling notifications and outbound API calls in Django. When a CRM update times out, can we recover without sending the customer another email?

**Milestone 1 · Feasibility harness.** This repository contains a comparison you can run locally. There is no installable Mailroom package yet.

## What happened

We sent one member update to three simulated destinations. Email always succeeds. The CRM first rejects the request, then applies the update and loses the reply. The webhook times out on its first call.

| Strategy | Email calls | CRM calls | Webhook calls | Outcome |
|---|---:|---:|---:|---|
| Retry the whole callback | 4 | 4 | 2 | All eventually acknowledged, with repeated effects |
| Persist a plan and track each destination | 1 | 2 | 1 | Email accepted. CRM and webhook need reconciliation |

The second strategy also survives losing the acknowledgment after committing the plan. The CRM double shows that a write can succeed even when the caller sees a timeout. Fewer calls come at a cost. Someone or something must resolve uncertain outcomes.

## Run the comparison

From this checkout with Python 3.12 and Git, in a fresh virtual environment, run

```sh
python -m pip install -r requirements.txt
python -m django test trial --settings=trial.settings -v 2
```

SQLite skips concurrent planning. With Podman running, use the same environment for all five tests against a disposable PostgreSQL 16 container.

```sh
bash postgres.sh
```

The tests use a real [Ledgerroom outbox](https://github.com/vvangelovski/ledgerroom/blob/3e0508926f3adbb39716efa6480b66b4ee1dab84/docs/workers.md) and in-process destination doubles. They make no provider calls. The harness advances retry and pause deadlines directly in the test database.

## Decision

Proceed to a persistent planner prototype. A simple callback is still a good fit for a single destination that safely accepts repeated calls.

Read the [two implementations](trial/comparison.py) and [fault scenarios](trial/tests.py). Tests cover replay, an empty plan, tenant isolation, conflicting content, rollback and 32 concurrent submissions using eight threads on PostgreSQL.

This trial assumes one source, synthetic events, one target per destination and a single dispatcher. It stores the full synthetic envelope. Do not use it with real customer data. Production work includes payload minimization, bounded retries, worker leases, operator reconciliation and a real HubSpot sandbox test. No exactly-once external delivery guarantee is implied.

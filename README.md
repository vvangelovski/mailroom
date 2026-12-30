<img src="icon.svg" width="80" height="80" alt="Mailroom logo">

# Mailroom

[Queue Django email, use Resend or REST, receive signed events and control delivery costs](docs/integrations.md)

Track outbound side effects in Django, one destination at a time. If a CRM request times out after an email succeeds, Mailroom keeps the email acknowledged and holds the uncertain request for review.

**Pre-beta development build · 0.1.0b1.dev1.** Install from a checkout with Python 3.12+ and Django 5.2 or 6.x. Ledgerroom and Backroom are optional. [Configure email, HubSpot, signed webhooks or debug delivery](docs/adapters.md).

[Run the getting-started tutorial](docs/getting-started.md) · [Operations and integration guide](docs/operations.md)

[Build a provider and configure account limits](docs/providers.md) · [Upgrade contract](docs/providers.md#upgrades)

[Choose a feature by use case](docs/use-cases.md) · [Release roadmap](ROADMAP.md) · [Run the maintenance benchmark](verification/README.md)

[Compare inspections and purchase approvals](verification/BENCHMARKS.md) · [Verify a provider](docs/conformance.md) · [Archive or restore a queue](docs/lifecycle.md)

[Batch machine deliveries](docs/providers.md#native-batches) · [Observe worker completions](docs/providers.md#observe-worker-completions) · [Optional SQS, EventBridge and SES](docs/aws.md)

[Wake an urgent delivery](docs/pilot.md#upgrade-and-wake-one-delivery) · [Rehearse an outage](docs/pilot.md#rehearse-an-outage) · [Evaluate a pilot](docs/pilot.md#evaluate-the-first-cohort)

## Is Mailroom a fit?

- **Starting without other Rooms?** [Try the standalone walkthrough](docs/adoption.md) with a local mailbox, one lost reply and queued Django email.
- **Upgrading?** [Read the schema 0012 release notes](docs/release.md) and [mount the standalone console](docs/console.md).

- **Draining a backlog?** [Compare single and batch workers](verification/BENCHMARKS.md#m75-comparison). Only independent machine deliveries qualify for batching. Recipient notifications keep their individual policy checks.

- **Trying it locally?** [Run a two-destination example](docs/getting-started.md) with SQLite and no credentials.
- **Choosing between a queue and Mailroom?** [Read the feasibility study](FEASIBILITY.md). It compares missing and duplicate effects, holds and SQL cost.
- **On call?** [Check the delivery state](docs/operations.md#what-should-i-do-with-this-delivery). [Investigate the attempt](docs/use-cases.md#investigate-a-missing-reply) before you resend.
- **Testing a relay?** [Check setup without sending](verification/RECOVERY.md#check-configuration-without-sending), then [run just the recovery check](verification/RECOVERY.md#run-and-diagnose) with at most one sandbox submission.

## What happened when replies were lost?

In the [29 December 2026 sandbox run](https://github.com/vvangelovski/mailroom/actions/runs/52504246479),
four inspections produced four HubSpot contact writes, four Postmark sandbox
submissions and four local signed webhooks. Five of the 12 outcomes were
initially unknown. All five were confirmed without another send. The harness
recorded no duplicates, false acceptances or remaining holds.

Postmark needed 11 detail lookups for four submissions. The harness retained
the message IDs before dropping replies. If your application loses the ID
and has no other evidence, leave the delivery on hold. The run measured
provider acceptance, not inbox arrival or exactly-once delivery.
[See the four cases and limitations](verification/README.md#recorded-sandbox-run).

The [worker interruption benchmark](verification/README.md#milestone-22-worker-interruption)
kills a worker before it learns the provider ID. A simulated authenticated
[Postmark Delivery callback](docs/feedback.md#postmark-recovery-without-a-message-id)
recovers the inspection without resending. Missing evidence leaves it held.
Operators can [bound read retries and measure recovery](docs/operations.md#bounded-observation-and-workload).

In a [separate live rehearsal](verification/RECOVERY.md#recorded-aws-run),
the worker lost the reply before learning the message ID. A Postmark sandbox
callback reached the AWS relay. Mailroom recovered with one submission,
one receipt and no operator decision. This is a single successful observation.
The [AWS Lambda and DynamoDB stack](verification/aws/README.md) provides a ready-to-upload relay.
Check the separate recovery artifact for evidence of a completed run.

## Recover from a provider outage

[Set incident thresholds](docs/operations.md#incident-thresholds) and
[review held deliveries in Backroom](docs/backroom.md#review-a-batch).
The [maintenance outage benchmark](verification/README.md#provider-outage)
queues 1,000 inspections, simulates lost replies and verifies recovery
through operator commands. Upgrade to migration 0012. Existing scripts that
apply manual decisions must now pass `--justification`.

## Resolve missing acknowledgements

A [provider receipt](docs/providers.md#receipt-lookup) can confirm the exact
delivery during an observation sweep. A missing receipt never triggers a resend.
The [optional Anymail bridge](docs/operations.md#optional-anymail) distinguishes
invalid addresses from unclassified bounces and supports opt-in API error handling.

## Distinguish SMTP failures

[SMTP outcomes](docs/adapters.md#smtp-outcomes) separate definite temporary
and permanent refusals from missing acknowledgments. A lost final reply
holds the attempt for reconciliation.

## Schedule or cancel deliveries

[Delivery windows and cancellation](docs/scheduling.md) apply to notifications and API calls. Workers honour start times and deadlines across retries. Stop older workers and migrate through 0012 before using these options.

## Reconcile email feedback

[Configure the optional signed relay](docs/feedback.md) to confirm uncertain attempts and apply hard-bounce or complaint blocks from authenticated provider evidence. The relay translates provider-specific callbacks. Existing senders remain unchanged by default.

## Try the private inbox

[Inbox setup and optional Frontroom block](docs/inbox.md) · Members can read, archive and restore messages. The unread count refreshes every 20 seconds while the page is active. From a checkout, run this Django-only demo and use the temporary login printed in the terminal.

```sh
python -m pip install .
python -m trial.inbox_demo
```

## Respect notification preferences

Use [Notification routes](docs/preferences.md) for recipient-facing messages. They require opt-in by default. Mailroom checks again when claiming work, including retries. The dashboard shows suppressed deliveries and the reason. Ordinary Route objects, including existing email routes, stay outside this policy until you migrate them.

## Inspect deliveries in Backroom

[Optional operations dashboard](docs/backroom.md) · Inspect account alerts, review feedback and resolve one or more verified outcomes with an audit trail. From a checkout, try it with synthetic events and no provider credentials.

```sh
python -m pip install . -r trial/backroom-requirements.txt
python -m trial.dashboard_demo
```

Use the loopback link and temporary login printed by the demo. Stop with Ctrl+C to discard the database.

## Plan a delivery

Run `python -m pip install .`, add `"mailroom"` to `INSTALLED_APPS` and run `python manage.py migrate`. Use the default database. Call the planner in the same transaction as your business change.

```python
from django.db import transaction
from mailroom.api import Notification, Route, enqueue

with transaction.atomic():
    # Save the reservation here.
    plan = enqueue(
        tenant="workshop-1",
        source="bookings",
        event_id="confirmed-42",
        event={"kind": "confirmed", "reservation": 42},
        routes=lambda: [
            Notification(
                "v1",
                "email",
                "confirm",
                "member:9",
                {"reservation": 42},
                channel="email",
                topic="confirmations",
            ),
            Route(
                "v1",
                "crm",
                "upsert",
                "member:9",
                {"revision": 7, "properties": {"last_booking": "42"}},
            ),
        ],
    )
```

On a fresh database, the CRM delivery is `ready` and the email is
`suppressed` because the member has not opted in. The suppressed payload
is cleared. To test the other path, [record consent](docs/preferences.md#recipient-choices)
before planning a new event. Changing a preference does not reopen a
suppressed delivery.

A tenant, source and event ID identify one decision, even if it has no recipients. The planner stores a fingerprint of the JSON event and freezes the routes on first acceptance. Reusing that identity with different content raises ValueError. The route callable runs inside the transaction. Keep it local and free of external effects. Supply JSON objects with string keys, opaque target references and minimal payloads. Route payloads are stored in clear text. Keep credentials and personal details out.

## Deliver and reconcile

Configure [MAILROOM_DESTINATIONS](docs/adapters.md) or supply a legacy `MAILROOM_SEND` callable and run `python manage.py mailroom_work --limit 100` repeatedly outside transactions. Use one worker on SQLite. PostgreSQL supports concurrent workers.

The callable receives a Delivery. Resolve credentials by `job.plan.tenant` and `job.account`, enforce authorization and check current suppression rules before sending. Use a stable external idempotency key scoped to this deployment and job, independent of the attempt token. Set provider timeouts below the 60-second lease.

| Adapter result | Worker decision |
| --- | --- |
| Legacy sender returns normally, even with False | The worker records acceptance. SDK providers must return None on acceptance. |
| Raise `mailroom.worker.Retryable` on a definite rejection | Retry after 5, 10, 20 and 40 seconds. The fifth rejection is terminal. |
| Raise `Rejected` | The worker records a definite failure. |
| Unconfirmed exception or abandoned lease | Hold as unknown unless a probe confirms acceptance. The next batch sweeps expired leases. |

Review unknown attempts by tenant. Check that the prior worker is stopped and verify remote state before using `mailroom.worker.reconcile(tenant="workshop-1", token=attempt.token, accepted=True, reference="ticket-17")`. Use False only with evidence of rejection. A timeout alone proves neither outcome. If uncertain, leave the job on hold. Restrict this operation to authorized staff. The reference records the decision's evidence.

## Optional Ledgerroom integration

Install the tested release with `python -m pip install 'ledgerroom[django]==0.1.0b4'`.

In your application, define `receive = ledger_sender(resolve)` using `mailroom.planner.ledger_sender`. Your resolve function takes a Ledgerroom Event and returns routes. Set `LEDGERROOM_SEND` to the dotted path of receive on a dedicated sender. Acknowledgment means the plan committed. Run the Mailroom worker separately. This adapter assumes a single Ledgerroom source on the default database.

The [inspection example](docs/use-cases.md#plan-an-inspection) shows which component owns each step from event publication through provider confirmation.

## Milestone 1 comparison

We sent one member update to three simulated destinations. Email always succeeds. The CRM first rejects the request, then applies the update and loses the reply. The webhook times out on its first call.

| Strategy | Email calls | CRM calls | Webhook calls | Outcome |
|---|---:|---:|---:|---|
| Retry the whole callback | 4 | 4 | 2 | All eventually acknowledged, with repeated effects |
| Persist a plan and track each destination | 1 | 2 | 1 | Email accepted. CRM and webhook need reconciliation |

The second strategy also survives losing the acknowledgment after committing the plan. The CRM double shows that a write can succeed even when the caller sees a timeout. Fewer calls come at a cost. Someone or something must resolve uncertain outcomes.

## Run the comparison and planner tests

From this checkout with Python 3.12 and Git, in a fresh virtual environment, run

```sh
python -m pip install -r requirements.txt
python -m django test trial --settings=trial.settings -v 2
```

SQLite skips the two concurrency tests. With Podman running, use the same environment for the full suite against a disposable PostgreSQL 16 container.

```sh
bash postgres.sh
```

The tests use a real [Ledgerroom outbox](https://github.com/vvangelovski/ledgerroom/blob/85d1756/docs/workers.md) and in-process destination doubles. They make no provider calls. The harness advances retry and pause deadlines directly in the test database.

## Decision

A simple callback is still a good fit for a single destination that safely accepts repeated calls.

Read the [two implementations](trial/comparison.py) and [fault scenarios](trial/tests.py). Tests cover replay, an empty plan, tenant isolation, conflicting content, rollback and 32 concurrent submissions using eight threads on PostgreSQL.

The original comparison in trial/comparison.py assumes one source, synthetic events, one target per destination and a single dispatcher. It stores the full synthetic envelope. Do not use it with real customer data. The persistent planner and adapter tests run separately from that trial. No exactly-once external delivery guarantee is implied.

# Choosing Mailroom features

Start with the business consequence of a missing reply. A disposable cache
refresh that tolerates repeats may need only a commit callback. For a
service visit that triggers emails, writes to a CRM and dispatches a partner,
a second call can be expensive. Mailroom lets each destination finish,
retry or wait for evidence independently.

## Plan an inspection

A technician reports a loose belt on press 7. The app saves inspection 42,
updates the customer record, emails the supervisor and informs a contractor.
Here is the planning step for an application with those three accounts
configured. Call this function inside the transaction that saves the
inspection. The application authorizes the contractor and resolves the
recipient before planning.

```python
from mailroom.api import Notification, Route, enqueue


def plan_inspection(inspection_id, customer, supervisor, partner, revision):
    event = {
        "inspection": inspection_id,
        "customer": customer,
        "supervisor": supervisor,
        "partner": partner,
        "revision": revision,
    }
    return enqueue(
        tenant="north",
        source="maintenance",
        event_id=f"inspection-{inspection_id}",
        event=event,
        routes=lambda: [
            Route(
                "contact",
                "crm",
                "upsert",
                customer,
                {
                    "revision": revision,
                    "properties": {"mr_result": "inspected"},
                },
            ),
            Notification(
                "summary",
                "email",
                "send",
                supervisor,
                {"inspection": inspection_id},
                channel="email",
                topic="inspection",
            ),
            Route(
                "dispatch", "partner", "post", partner, {"inspection": inspection_id}
            ),
        ],
    )
```

Use opaque identifiers. Configure the CRM field allowlist, email template
and partner endpoint using the [adapter guide](adapters.md). The supervisor
must opt in before planning. These are example application routes. The
[sandbox run](../verification/README.md#recorded-sandbox-run) uses its own
synthetic recipients and an in-process webhook.

| Situation | Feature and expected effect |
| --- | --- |
| The inspection transaction rolls back | [Transactional planning](getting-started.md#plan-once) rolls back its plan too. Run the worker outside the transaction. |
| A mobile client replays inspection 42 | The same tenant, source, event ID and event content reuse the frozen routes, even if the first plan was empty. Conflicting content raises an error. Give a correction a new event ID. |
| Email succeeds while the CRM times out | The accepted email stays closed. Only the CRM needs investigation. A definite temporary partner refusal can retry separately. |
| Ledgerroom already records the inspection | Use [ledger_sender](../README.md#optional-ledgerroom-integration) to turn its event into a plan. Ledgerroom acknowledgement means the plan committed. Mailroom still has to dispatch it. |

## Choose a destination

| Need | Use | What to check |
| --- | --- | --- |
| Exercise a supplier route before obtaining credentials | [Debug](adapters.md#start-with-a-dry-run) | Inspect the logged delivery ID and key. Debug acceptance completes the delivery. Switching adapters requires a new event to send for real. |
| Send a booking confirmation | [Email](adapters.md#configure-the-three-destinations) with a Notification | Resolve one mailbox from the tenant and target. Render text and optional HTML. Acceptance proves the backend accepted a submission. Track delivery separately. |
| Synchronize a customer's latest visit | [HubSpot](adapters.md#contact-projection) | Use a unique external ID and increasing revision. A matching projection can avoid a write. A newer remote revision prevents a stale overwrite. |
| Tell a contractor to dispatch a crew | [Signed webhook](adapters.md#webhook-receiver) | Verify the timestamp and HMAC. Store the delivery key with the dispatch in one receiver transaction so a replay cannot dispatch a second crew. |
| Keep an internal repair request visible | [Private inbox](inbox.md) | Resolve membership on every request. The recipient can mark the item read, archive it and restore it. Use the polled unread count for a badge. |
| Show the same mailbox in an existing portal | [Frontroom block](inbox.md#optional-frontroom-page) | Reuse the inbox and its tenant checks. No second delivery route is needed for the page. |
| Submit a shipment to another API | [Provider SDK](providers.md) | Implement `deliver(message)`, forward the stable key and classify refusals. Run `check_adapter` against an isolated fixture. Use [receipt lookup](providers.md#receipt-lookup) if the carrier can prove acceptance. |
| Migrate an existing custom sender | [Legacy callable](../README.md#deliver-and-reconcile) | `MAILROOM_SEND` bypasses registry limits. A normal return counts as acceptance, including False. Raise an explicit exception for failure. |

## Decide who receives a message and when

- **Topic preference.** A customer wants repair updates but declines surveys.
  Use distinct [Notification topics](preferences.md#recipient-choices).
  Preview with `suppression_reason`. A later opt-out stops a waiting retry
  when it is claimed. Plain Route objects do not enforce this policy.
- **Mailbox block.** A complaint overrides an email opt-in. Record the actor
  and evidence with [set_suppression](preferences.md#channel-blocks).
  Clearing a bounce leaves a separate complaint active. Suppression drops
  the queued payload. Opting back in does not revive the old job.
- **Time window.** A reminder is useful only from 08:00 until a 10:00 visit.
  Set [not_before and expires_at](scheduling.md) with aware datetimes.
  The start is inclusive and expiry exclusive. A late worker skips it.
- **Cancellation.** A technician reschedules the visit. [Cancel](scheduling.md#cancel-one-destination)
  the pending reminder in the same transaction and plan the replacement
  under a new event ID. A claimed message cannot be recalled. An uncertain
  attempt still needs evidence.

## Operate multiple accounts

| Situation | Decision |
| --- | --- |
| Two workshops use the same account nickname | Map each tenant/account pair separately. For customer-managed accounts use a [resolver](operations.md#dynamic-destinations) with trusted configuration. Never reassign a queued identity to another customer's credentials. Keep limits in the static mapping. |
| A vendor permits 30 calls a minute | Use a [quota and period](providers.md#account-limits) to limit claims. Add spacing to smooth bursts. Failed attempts consume quota. Accounts sharing one credential need a shared limit outside Mailroom. |
| A vendor throttles or repeatedly fails | Honour Retry-After and backoff on definite temporary refusal. Set a failure threshold and cooldown to pause the affected account. An unknown delivery stays held when the cooldown ends. |
| A nightly import must drain and exit | Use a bounded worker batch. For ongoing traffic [supervise a loop](operations.md#supervise-workers), allow graceful shutdown and keep transport timeouts below the lease. Use PostgreSQL for concurrent workers. |
| An SMTP provider refuses a recipient | [Explicit SMTP replies](adapters.md#smtp-outcomes) distinguish temporary refusals from permanent failures. Losing the final reply after submission leaves an uncertain outcome. |
| An email API returns 429 | Enable [Anymail classification](operations.md#optional-anymail) only after verifying the backend submits once and throttling means refusal. Ambiguous server errors stay held. |

## Investigate a missing reply

Suppose the contractor accepted dispatch 42 but the worker lost its connection.
The team must find out whether a crew is already on the way.

1. **Locate the attempt.** Use [stats and alerts](operations.md#resolve-uncertain-outcomes)
   to flag old holds. In [Backroom](backroom.md#investigate-an-uncertain-delivery),
   filter by tenant and destination and inspect the attempt timeline. A lease
   expiry says the worker stopped reporting. It says nothing about the crew.
2. **Look for proof.** Preview `mailroom_ops observe`. A boolean probe can
   confirm an exact remote match. An SDK receipt must carry the expected
   delivery key and a reference. Apply verified matches. A missing record
   or a newer revision alone cannot justify another dispatch.
3. **Accept authenticated feedback.** For email, a [signed relay](feedback.md)
   or the [Anymail bridge](operations.md#optional-anymail) can correlate a
   provider event with an attempt. Ignore untrusted metadata. The Postmark
   test fixture uses the raw bounce type to distinguish hard from soft.
4. **Resolve or wait.** An authorized operator can record acceptance with
   a ticket using `reconcile`. Record rejection only after the old worker
   has stopped and the receiver confirms it did not act. This may schedule
   a retry. If neither outcome is proven, keep the hold.
5. **Handle an outage in bulk.** When the contractor confirms a group of
   jobs with one ticket, [review them together in Backroom](backroom.md#review-a-batch).
   For mixed results, preview a tenant-specific
   [decision file](operations.md#resolve-uncertain-outcomes) of up to 1,000
   verified attempts. Supply `--justification` when applying the file. Applying the file is atomic. A stale decision aborts
   the batch, so refresh evidence before resubmitting.
6. **Limit retention.** After the support window, preview `mailroom_ops redact`
   for accepted and failed deliveries. Redaction preserves evidence, targets,
   inbox entries and plan identity. Manage provider copies separately.

## Test a change before deployment

Use the [Django tutorial](getting-started.md) for a first adapter. Run the
[offline fault suite](../verification/README.md#reproduce-offline) when changing
recovery logic. Use the maintenance lab to exercise real inspection commands.
Reserve the [sandbox smoke test](../verification/README.md#controlled-provider-smoke-test)
for checking provider behaviour with disposable accounts.

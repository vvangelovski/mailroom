# Retention and recovery

Run these commands from the trusted application environment against the
default database. Back up the complete database first. Include the business
tables, Mailroom plans, delivery history, feedback, preferences and account
windows. A payload archive alone cannot restore a queue.

## Rehearse before an incident

[Run the disposable database drill](../verification/BENCHMARKS.md#restore-drill)
before planning a pilot restore. It verifies the snapshot gap with a complete
independent journal. In a real incident a missing lookup can be delayed.
Leave the attempt held until someone can prove the outcome. Inventory business
events committed after the snapshot separately because they may be absent
from both the restored business tables and the queue.

## Archive before clearing payloads

For a tenant that keeps terminal payloads for 90 days, preview a bounded
batch, review the delivery IDs, then apply with a new private path.

```sh
python manage.py mailroom_lifecycle archive --tenant north --days 90 --limit 100
python manage.py mailroom_lifecycle archive --tenant north --days 90 --limit 100 \
  --output /private/archives/north-001.json --apply
```

The tenant and retention period are explicit on every run. Apply selects
the oldest eligible IDs again. Stop concurrent cleanup if the exact preview
set matters. Each batch contains at most 1,000 deliveries. Only accepted
or failed rows with nonempty payloads and a due timestamp at or before the
cutoff qualify. Recent resolutions and feedback protect the row. Empty
results create no file. Use a new filename for each nonempty batch.

The JSON file contains **sensitive data** including recipient identities,
payloads, evidence references, provider event IDs and operator decisions.
Use an access-controlled, encrypted directory outside source control with
its own retention and deletion policy. The command creates a private file,
flushes it and publishes it using a hard link without overwriting existing
files. Use a local filesystem that supports hard links and directory sync.
Publication precedes the database commit. After a failure, check for an
extra archive copy before retrying. A write failure rolls back the database
changes. The database retains identity, target, attempt history, receipts,
preferences and inbox contents. This operation clears only the payload.
The existing redact command skips archival and has its own eligibility rules.

## Restore after losing local acknowledgement history

A delivery marked ready in a snapshot might already have taken effect
outside the database. Never start sending directly from a stale snapshot.

1. Stop all workers, schedulers, producers and inbound callbacks. Isolate
   the restored application from provider writes. Set `MAILROOM_PAUSED = True`
   on every instance before starting it. New work calls then return a paused
   result. This setting cannot stop requests already in flight.
2. Restore the complete snapshot and migrate through 0012. Reconcile
   business events, post-snapshot changes, opt-outs and provider activity
   against independent evidence. Recover any missing events separately.
3. For **every tenant**, preview and quarantine all ready and retrying rows.
   Repeat with the same incident reference until the count reaches zero.

   ```sh
   python manage.py mailroom_lifecycle quarantine --tenant north --limit 500
   python manage.py mailroom_lifecycle quarantine --tenant north --limit 500 \
     --actor ops-7 --reference incident-427 --apply
   ```

4. Check the [incident dashboard](backroom.md) or `mailroom_ops stats`.
   Existing unknown deliveries remain held. A restore hold creates an
   audited `restore_gap` marker without incrementing the send count. Sending
   leases are preserved. Allow all old workers to stop and leases to expire.
   On restart the worker reconciles early feedback or holds expired attempts.
5. Once the restored state and tenant coverage have been reviewed, clear
   the pause and resume in a controlled window. Use observation and
   [verified decisions](operations.md#resolve-uncertain-outcomes). Require
   positive proof of rejection before authorizing a retry. Leave uncertain
   or conflicting effects held. Check the account windows and overdue
   counts before restarting normal production traffic.

Reversing 0010 loses the restore batch audit links. Preserve audit history
before any downgrade. Do not mix versions of worker, receiver and controls.

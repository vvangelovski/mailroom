# Operate Mailroom with Django

The console works with Django auth, sessions, CSRF protection, static files
and templates with APP_DIRS enabled. No Backroom installation is required.
For an existing Backroom site, use the [admin integration](backroom.md).
Both interfaces use the same forms and decision service.

## Mount the console

```python
from django.urls import path
from mailroom.dashboard import Dashboard

console = Dashboard(
    tenant=lambda request: request.user.organization_slug,
    can_reconcile=lambda request, tenant: request.user.has_perm("ops.verify_receipts"),
)
urlpatterns = [path("staff/", console.urls)]
```

Replace organization_slug with your server-authorized tenant lookup.
Return None when membership is missing. Never trust a URL parameter or
a tenant supplied in a form. Replace the example ops permission with
your application's authorization rule. Set LOGIN_URL and collect static
assets. Open `/staff/mailroom/operations/`.

| Action | Requirements |
| --- | --- |
| List and filter by account or state | Active authenticated staff, a tenant and mailroom.view_delivery |
| Inspect a delivery | Same scope, including direct links to an ID |
| Record evidence | All the above, mailroom.change_delivery and a positive can_reconcile decision |
| Review a group | Unknown attempts for one account, at most 30 per preview |

The default is read-only. Unassigned staff get 403. Foreign delivery IDs
return 404 for an authorized viewer. Protect all authenticated traffic.
Views disable caching. Django's CSRF and signing protections do not replace
server-side authorization. Never embed credentials or addresses in event
IDs, rule names, evidence references or reasons. These fields are visible.
The timeline omits raw payloads, destination targets and provider responses.

## Resolve an incident

1. Filter for unknown attempts on one account. Inspect the attempt time,
   diagnostic, receipt history and the prior worker's status.
2. Verify the effect independently. A negative decision may schedule
   another submission. Leave the hold untouched when evidence is incomplete.
3. Select only attempts covered by the same evidence. Record an opaque
   reference and reason. Preview the selection and verify the affected IDs.
4. Apply within ten minutes using the same user and tenant. An expired,
   tampered, reused or stale preview cannot partially update the selection.
   A changed destination identity invalidates the entire preview.
   Refresh after a conflict. Inspect the decision batch and operator in
   each timeline. The [CLI](operations.md) uses the same atomic decisions.

A signed preview protects integrity but its contents remain readable.
Keep the signing key shared across workers and rotate it deliberately.

## Separate failures from uncertainty

A definitive rejection or exhausted retry policy leaves a terminal failed
delivery outside the worker queue. To track investigation without resending,
use the following in an authorized operator service.

```python
from mailroom.api import poison_queue, quarantine

for row in poison_queue("north")[:20]:
    print(row["pk"], row["account"], row["attempts"])

# Only after assigning the failed delivery to an incident.
quarantine(
    tenant="north", delivery_id=delivery_id, actor=operator_id, reference=ticket_id
)
```

Quarantine records ownership and time. The failed state is retained.
Repeating the same record is safe. A different reference conflicts.
This operation cannot release a hold, retry a send or change another tenant.
Resolve the underlying issue and authorize a new business event separately.

## Protect a provider under load

Set a destination policy such as `{"backoff": 5, "adaptive_max": 120}`.
Consecutive retryable failures increase the account delay exponentially.
The cap applies to the adaptive component. A longer provider delay or
circuit cooldown wins. Acceptance resets the failure count. Unknown attempts
remain held. Use individual workers with this policy. A native batch worker
refuses paced, adaptive or circuit-protected accounts.

## Export measurements

```python
from mailroom.telemetry import Prometheus, observers

exporter = Prometheus()
MAILROOM_OBSERVER = observers(exporter)
```

Expose exporter.render() through your existing restricted metrics endpoint
using text/plain version 0.0.4. Counters live in one worker process. Scrape
each process or forward events to your own collector. The only dimensions
are outcome and batch size. The elapsed-seconds counter is per delivery, so
a batch contributes its shared duration once per entry. It cannot measure
provider billing time. With the telemetry extra installed, add
`opentelemetry()` to observers after configuring a meter provider. The
request_size histogram is also weighted by delivery count. Export failures
cannot undo delivery. Monitor collector health separately.

## Estimate capacity and cost

```python
from mailroom.telemetry import capacity

estimate = capacity(
    tenant="north",
    account="dispatch",
    per_second=25,
    attempt_micros=10,
    reads=40,
    read_micros=2,
)
```

Supply prices in millionths of one currency unit. These sample values are
illustrative. Estimated cost uses all retained attempt counts, including
ambiguous attempts, plus your independently measured reads for that same
period. For a per-request batch tariff, use provider request counts instead.
Drain seconds rounds the eligible backlog divided by your measured sustained
rate up to the next second. It excludes future arrivals, holds, throttling,
retries and account availability. Check the [pilot evidence](pilot.md) before
changing capacity or increasing tenant count.

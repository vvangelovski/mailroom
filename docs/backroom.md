# Delivery operations in Backroom

Follow the [missing dispatch example](use-cases.md#investigate-a-missing-reply) to decide whether to confirm, retry or wait.

The integration is optional. Mailroom uses Django alone for planning and dispatch. The dashboard runs without Ledgerroom. No Mailroom models need to be registered with the admin site.

## Installation

Install Mailroom and Backroom in a project with Django admin, sessions, authentication, messages, CSRF protection, static files and app template discovery. The demo pins a tested Backroom revision in [trial/backroom-requirements.txt](../trial/backroom-requirements.txt). Include both `mailroom` and `backroom` in INSTALLED_APPS. Run migrations through Mailroom 0012 and collect static files for deployment.

Mount the mixin before your AdminSite class. The following assumes your application already provides a membership lookup that verifies the current user and active workspace on every request.

```python
from backroom import site_urls
from django.contrib import admin
from django.urls import path
from mailroom.contrib.backroom import MailroomMixin
from myapp.access import active_membership


class Operations(MailroomMixin, admin.AdminSite):
    def mailroom_tenant(self, request):
        member = active_membership(request)
        return member.tenant_key if member else None

    def mailroom_can_reconcile(self, request, tenant):
        member = active_membership(request)
        return bool(member and member.tenant_key == tenant and member.can_reconcile)


site = Operations(name="ops")
urlpatterns = [path("ops/", site_urls(site))]
```

Link to `ops:mailroom_operations` or add `/ops/mailroom/operations/` to the Backroom sidebar. See [demo settings](../trial/dashboard_settings.py). Never take the tenant directly from a query parameter. The demo uses fixed usernames solely for synthetic data.

The site checks active staff access. A viewer also needs a tenant returned by the site and the Django permission `mailroom.view_delivery`. A decision requires `mailroom.change_delivery` and explicit approval from mailroom_can_reconcile. Both hooks deny access by default. Keep raw Delivery, Plan, Window and Attempt models out of unrestricted admin views.

Suppressed deliveries are terminal. Open one to see its channel, topic and [decision reason](preferences.md). No reconciliation action is available for suppression.

## Investigate an uncertain delivery

1. Open the uncertain queue for the destination. Its cards count all deliveries in this tenant. Availability describes the local account window, not a remote health check.
2. Open the delivery. Match the event ID, operation and timestamps to a provider record. The page omits payloads, target identities and provider error bodies. Use opaque event IDs and evidence references.
3. Check the previous worker has stopped. If acceptance is uncertain, leave the job on hold. Do not infer rejection from a timeout.
4. Confirm acceptance to close the job, or record a verified rejection to schedule only that delivery if attempts remain. Supply a ticket or receipt ID and explain how you verified it. The attempt records the staff user ID and decision time.
5. A completed, stale or foreign attempt cannot be submitted again. Terminal failures remain read-only. A corrected event needs its own deliberate reissue.

## Review a batch

Try the [local demo](../trial/dashboard_demo.py) with the CRM card. It
contains two synthetic holds so you can preview both without contacting a provider.

Select the uncertain count on a destination card. An authorized operator
can choose up to 30 holds on one page. Only group results covered by one
ticket and the same verified outcome. Use separate batches for acceptances
and explicit rejections. For mixed evidence use the [operator command](operations.md#resolve-uncertain-outcomes).

1. Check each delivery timeline against the provider journal. The timeline
   includes feedback type, local receipt ID and time. Provider event IDs and
   message bodies stay out of the page.
2. Supply the outcome, reference and reason. Confirm the previous workers
   stopped. Select **Preview decisions** to review the source, event and
   operation of each delivery before applying.
3. Apply the signed preview within ten minutes. The server checks the active
   tenant, staff identity, permissions and attempt states again. If any
   selection changed, the batch rolls back. Refresh before another attempt.
4. Inspect a delivery to see the decision, reason, operator and shared batch
   ID. Leave anything without positive evidence on hold.

Dashboard thresholds follow [the operator settings](operations.md#incident-thresholds).
A refresh reads the local database only.

## Verify

```sh
python -m django test trial.dashboard_checks --settings=trial.dashboard_settings
```

The integration tests exercise the actual Backroom routes with Django's client. The standalone wheel test verifies both dashboard assets and the absence of Backroom and Ledgerroom.

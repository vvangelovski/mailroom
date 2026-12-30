# Private inbox

For an internal repair request, [choose how members will see the notice](use-cases.md#choose-a-destination).

Install Mailroom, enable Django auth, sessions and static files, use Django templates with APP_DIRS, and apply migrations through 0005. Include the session, authentication and CSRF middleware. Collect static files for deployment. The built-in inbox works with Django alone.

## Try it in a checkout

Run `python -m pip install .` followed by `python -m trial.inbox_demo`. Open the loopback link and use the temporary login printed in the terminal. The demo uses synthetic messages in an in-memory database. Stop it with Ctrl+C.

## Resolve the signed-in member

Configure MAILROOM_INBOX_SCOPE with a callable or dotted path. It must return a pair of strings matching your notification tenant and target, or None to deny access. Use the same authorized membership lookup for every request. Never use an unverified tenant or recipient supplied by the browser.

```python
# settings.py
MAILROOM_INBOX_SCOPE = "myapp.members.inbox_scope"
MAILROOM_DESTINATIONS = {
    ("north", "inbox"): {"adapter": "mailroom.inbox.Inbox"},
}
```

```python
# myapp/members.py
def inbox_scope(request):
    member = active_membership(request)  # Your server-side authorization check
    if member:
        return str(member.tenant_key), f"member:{member.pk}"
```

```python
# urls.py
from django.urls import include, path

urlpatterns = [path("inbox/", include("mailroom.urls"))]
```

The inbox shows 20 entries per page. The unread count excludes archived entries. Read, unread, archive and restore are CSRF-protected POST actions. Archived entries keep their read status. Requests without an active authenticated membership are denied. The page and fragment use private, no-store responses. Exclude the inbox from any site cache that ignores these headers.

## Send a notification

```python
from mailroom.api import Notification, enqueue
from mailroom.preferences import set_preference

set_preference(
    tenant="north",
    target="member:9",
    channel="inbox",
    topic="bookings",
    enabled=True,
    actor="member:9",
    reference="settings-1",
)

enqueue(
    tenant="north",
    source="booking",
    event_id="confirmed-42",
    event={"id": 42},
    routes=lambda: [
        Notification(
            "confirmation-v1",
            "inbox",
            "notify",
            "member:9",
            {"title": "Booking confirmed", "body": "Your slot is reserved."},
            channel="inbox",
            topic="bookings",
        )
    ],
)
```

Record actual choices in your settings flow. The example assumes the member opted in. Run `python manage.py mailroom_work` with the registry enabled. A legacy MAILROOM_SEND callback takes precedence over the registry. Use nonempty plain text up to 200 characters for title and 16,000 for body. HTML is escaped.

An entry is unique per delivery. A crash between insertion and acknowledgment may leave an unknown delivery with an existing entry. Verify that entry before reconciling. Archiving hides content from the default view and does not erase the entry or its delivery payload. Choose stable, non-recycled recipient identifiers and set application retention rules.

## Optional Frontroom page

Mount the inbox URL before Frontroom's catch-all. Add `("inbox", InboxBlock())` from `mailroom.contrib.frontroom` to a Wagtail StreamField on a page whose first base is Frontroom's PrivatePageMixin. Apply your page migration. The block shows the unread count and three latest active titles. Editor preview uses synthetic data. The block refuses public page contexts.

The block uses Frontroom's data-live refresh. The standalone inbox polls its current folder every 20 seconds while visible and avoids replacing focused controls or selected text. Both pages work on manual refresh without JavaScript. Automatic refresh depends on the hosting template loading the relevant scripts.

## Local checks

```sh
python -m django test trial.inbox_checks --settings=trial.inbox_settings
python -m pip install -r trial/frontroom-requirements.txt
python -m django test trial.frontroom_checks --settings=trial.frontroom_settings
```

# Try Mailroom in a new Django application

Start here to deliver an inspection to a dispatcher. This example sends
nothing over the network. It uses the same provider registry, queue and
lease checks as a deployed worker. [CI executes every Python block](../ci/beta.py)
from an installed wheel in an isolated interpreter.

## Create a disposable application

Install the checkout with `python -m pip install .`. Run these examples in
one fresh Python session. An existing application should instead add
`mailroom` to INSTALLED_APPS, run `python manage.py migrate mailroom` and
keep its own settings. See [upgrade notes](release.md) before changing workers.

```python
import django
from django.conf import settings
from django.core.management import call_command

settings.configure(
    INSTALLED_APPS=["mailroom"],
    SECRET_KEY="disposable-tutorial-only",
    DEBUG=True,
    USE_TZ=True,
    DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
)
django.setup()
call_command("migrate", verbosity=0)
```

## Declare the event

The tenant must come from your authorized business record. Include a stable
event identity and a snapshot of every routing input. A new revision is a
new event. Choose destinations in trusted application code. A machine Route
does not check recipient preferences. Use [Notification](preferences.md)
for people.

```python
from mailroom import deliver
from mailroom.api import Route, work
from mailroom.development import Mailbox

box = Mailbox()
settings.MAILROOM_DESTINATIONS = {
    ("north", "dispatch"): {"adapter": lambda: box},
}
settings.MAILROOM_EVENTS = {
    "inspection.approved": {
        "tenant": lambda inspection: inspection["tenant"],
        "identity": lambda inspection: inspection["event"],
        "snapshot": lambda inspection: dict(inspection),
        "routes": {
            "dispatch": lambda inspection: Route(
                "v1",
                "dispatch",
                "notify",
                inspection["team"],
                {"job": inspection["job"]},
            )
        },
    }
}
call_command("check", verbosity=0)
```

## Commit before sending

Save the business update and the delivery plan inside the same transaction
on the default database. A repeated identity returns the existing plan.
Changing the snapshot or destination set for that identity raises ValueError.

```python
from django.db import transaction

inspection = {"tenant": "north", "event": "42.1", "team": "electrical", "job": 42}


def approve(record):
    return deliver(
        event="inspection.approved", instance=record, destinations=["dispatch"]
    )


with transaction.atomic():
    first = approve(inspection)
    assert approve(inspection) == first
    assert box.messages == []

assert work()["accepted"] == 1
assert [m.payload for m in box.messages] == [{"job": 42}]
```

Use `python manage.py mailroom_work --loop --idle-seconds 2` in a separate
process on a persistent database. The development mailbox lives in one
process and records sensitive payloads in memory. Only use synthetic data
with DEBUG enabled. Its scenarios are accepted, rejected, throttled, lost
and no_write. A real destination should use [the provider contract](providers.md).

## See what a lost reply means

```python
from mailroom.api import metrics, reconcile

box.scenario = "lost"
second = approve({**inspection, "event": "42.2"})
assert work()["unknown"] == 1
assert metrics("north")["states"]["unknown"] == 1
work()
assert len(box.messages) == 2

# Only the disposable receiver journal proves this particular write.
from mailroom.destinations import key

job = second.deliveries.get()
assert box.messages[-1].idempotency_key == key(job)
reconcile(
    tenant="north",
    token=job.attempt_set.get().token,
    accepted=True,
    reference="lab-journal-2",
    actor="tutorial",
)
assert metrics("north")["states"] == {"accepted": 2}
```

In production use the [operations console](console.md) or a trusted receipt
lookup. An unanswered query cannot justify a negative decision.

## Import a group of approvals

```python
from mailroom.api import enqueue_many

events = [
    (
        str(i),
        {"order": i},
        lambda i=i: [Route("v1", "dispatch", "purchase", "supplier", {"order": i})],
    )
    for i in range(10)
]
box.scenario = "accepted"
plans = enqueue_many(tenant="north", source="approval", events=events)
assert plans == enqueue_many(tenant="north", source="approval", events=events)
assert work()["accepted"] == 10
```

Submit 1–500 triples for one tenant and source. Keep factories pure and
bind loop variables at definition time. The return order follows the input.
The first occurrence of a repeated ID defines the routes. Conflicting
snapshots roll back the whole group. Databases without bulk-return support
use sequential planning inside the transaction. This API groups database
work. [Provider batching](providers.md#native-batches) is a separate choice.

## Protect revision order

```python
from mailroom.api import enqueue_revision, RevisionBlocked


def publish(revision):
    return enqueue_revision(
        tenant="north",
        stream="purchase-42",
        revision=revision,
        route=Route("v1", "dispatch", "project", "supplier", {"revision": revision}),
    )


publish(1)
try:
    publish(2)
except RevisionBlocked:
    pass
else:
    raise AssertionError("Revision 2 overtook revision 1")
assert work()["accepted"] == 1
publish(2)
assert work()["accepted"] == 1
```

Streams are scoped by tenant, account and stream name. Use consecutive
positive revisions starting at one. Keep a blocked revision with the producer
and resubmit it after acceptance. A failed, expired or unresolved predecessor
blocks progress. Never bypass the guard by changing stream names. Provider
acceptance does not imply downstream processing order. Consumers must also
reject stale updates.

## Adopt Django email incrementally

For one trusted tenant, set EMAIL_BACKEND to the queue backend. The example
uses Django's memory backend downstream. Production needs an independent
transport. Existing templated Mailroom Email adapters use Django's default
transport, so migrate those routes first or instantiate QueueBackend directly.

```python
from django.core import mail
from mailroom.email import PlainText

settings.EMAIL_BACKEND = "mailroom.email.QueueBackend"
settings.MAILROOM_EMAIL = {
    "tenant": "north",
    "account": "notices",
    "sender": "desk@example.org",
    "topic": "inspection",
    "default_enabled": True,
}
settings.MAILROOM_DESTINATIONS["north", "notices"] = {
    "adapter": PlainText,
    "options": {"backend": "django.core.mail.backends.locmem.EmailBackend"},
}
call_command("check", verbosity=0)
assert (
    mail.send_mail("Visit", "Confirmed", "desk@example.org", ["tech@example.org"]) == 1
)
assert work()["accepted"] == 1
assert mail.outbox[0].body == "Confirmed"
```

The return count is queued, unsuppressed messages. The backend accepts one
recipient per message, the configured sender, plain text and optionally one
HTML alternative. CC, BCC, reply-to, attachments and extra headers are rejected. It records the address
as target and stores subject, body and optional HTML in the database. Treat backups as
personal data. Use the opt-in default unless your application has a basis
for enabling that topic. Each send generates a new event ID. For replay-safe
business commands prefer explicit event identities. A transaction rollback
discards queued messages. No email leaves the application before dispatch.

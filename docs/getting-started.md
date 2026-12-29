# First delivery and recovery

For a multi-destination example, [plan a maintenance inspection](use-cases.md#plan-an-inspection).

Use Python 3.12 in a fresh virtual environment. From the checkout run
`python -m pip install .` and `python -I ci/tutorial.py`. This runs every
Python block below in order in an isolated interpreter. The example uses
an in-memory database, synthetic recipients and no network.

## Create the tables

```python
import django
from django.conf import settings
from django.core.management import call_command

settings.configure(SECRET_KEY="trial", INSTALLED_APPS=["mailroom"],
                   DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3",
                                           "NAME": ":memory:"}})
django.setup()
call_command("migrate", verbosity=0)
```

## Plan once

An existing project adds mailroom to INSTALLED_APPS and migrates normally.
Call enqueue in the business transaction. Two submissions of the same
event must share the same plan. These are machine calls. For human messages
use [Notification and preferences](preferences.md).

```python
from django.db import transaction
from mailroom.api import Route, decisions, enqueue, metrics, work
from mailroom.models import Attempt

def plan():
    return enqueue(tenant="north", source="shop", event_id="42",
                   event={"order": 42},
                   routes=lambda: [Route("v1", name, "sync", "order:42", {"id":42})
                                   for name in ("crm", "warehouse")])

# A cancelled business transaction must leave no work behind.
with transaction.atomic():
    cancelled = plan()
    transaction.set_rollback(True)
assert not type(cancelled).objects.filter(pk=cancelled.pk).exists()

with transaction.atomic():
    # Save the business change here, on the same database.
    first = plan()
assert first.pk == plan().pk and first.deliveries.count() == 2
```

## Lose an acknowledgment

The CRM accepts the change and the simulated response disappears.
The next worker must leave it alone.

```python
received = []
def send(job):
    received.append(job.account)
    if job.account == "crm":
        raise TimeoutError()

work(send)
work(send)
assert sorted(received) == ["crm", "warehouse"]
assert metrics("north")["states"] == {"accepted": 1, "unknown": 1}
```

## Confirm with evidence

Only resolve an attempt after independent confirmation. Here the simulated
CRM recorded the order. A real application must authorize the operator.

```python
token = Attempt.objects.get(outcome="unknown").token
evidence = [{"token": str(token), "accepted": True, "reference": "crm-receipt-42"}]
assert decisions("north", evidence, actor="operator") == 1
assert metrics("north")["states"]["unknown"] == 1
decisions("north", evidence, actor="operator", apply=True)
assert metrics("north")["states"] == {"accepted": 2}
work(send)
assert len(received) == 2
print("Two destinations accepted, two calls")
```

Expected output is `Two destinations accepted, two calls`. If you remove
the evidence step, the CRM stays unknown. A timeout alone cannot tell you
whether the receiver acted. Try changing the CRM branch to raise before
recording the call. The safe response is to investigate, never to assume
the example receipt exists.

Next configure [adapters](adapters.md), [delivery windows](scheduling.md)
and [operations](operations.md). Never send external traffic inside the planner.

## Register a provider

```python
from mailroom.api import Adapter, Policy

class Warehouse:
    def deliver(self, message):
        received.append(message.idempotency_key)

settings.MAILROOM_DESTINATIONS = {
    ("north", "api"): {"adapter": Adapter, "options": {"provider": Warehouse()},
                       "policy": {"quota": 10, "period": 60, "failure_limit": 3}}
}
enqueue(tenant="north", source="shop", event_id="43", event={"order":43},
        routes=lambda: [Route("v1","api","sync","order:43",{"id":43})])
assert work()["accepted"] == 1
assert len(received[-1]) == 64
```

See [provider conformance and upgrades](providers.md).

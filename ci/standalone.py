"""Execute against the installed distribution outside the checkout."""

from importlib.util import find_spec
from importlib.resources import files

import django
from django.conf import settings
from django.core.management import call_command

assert find_spec("ledgerroom") is None
assert find_spec("backroom") is None
assert find_spec("frontroom") is None
for asset in (
    "templates/mailroom/inbox.html",
    "templates/mailroom/inbox_list.html",
    "templates/mailroom/frontroom.html",
    "static/mailroom/inbox.js",
    "static/mailroom/inbox.css",
    "templates/mailroom/operations.html",
    "templates/mailroom/detail.html",
    "templates/mailroom/batch.html",
    "static/mailroom/operations.css",
):
    assert files("mailroom").joinpath(asset).is_file()
settings.configure(
    INSTALLED_APPS=["mailroom"],
    SECRET_KEY="test",
    DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
)
django.setup()
call_command("migrate", verbosity=0)
call_command("makemigrations", "mailroom", check=True, dry_run=True)

from mailroom.planner import enqueue, Route  # noqa: E402
from mailroom.worker import work  # noqa: E402

plan = enqueue(
    tenant="shop",
    source="orders",
    event_id="42",
    event={"id": 42},
    routes=lambda: [Route("receipt-v1", "email", "confirm", "member:9", {"id": 42})],
)
seen = []
assert work(lambda job: seen.append(job.plan_id))["accepted"] == 1
assert seen == [plan.pk]

from mailroom.planner import Notification  # noqa: E402
from mailroom.preferences import set_preference  # noqa: E402

set_preference(
    tenant="shop",
    target="member:9",
    channel="email",
    topic="news",
    enabled=False,
    actor="member:9",
    reference="demo",
)
blocked = enqueue(
    tenant="shop",
    source="orders",
    event_id="43",
    event={},
    routes=lambda: [
        Notification(
            "news",
            "smtp",
            "send",
            "member:9",
            {},
            channel="email",
            topic="news",
            default_enabled=True,
        )
    ],
)
assert blocked.deliveries.get().suppression == "opted_out"

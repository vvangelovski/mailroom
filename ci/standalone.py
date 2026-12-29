"""Execute against the installed distribution outside the checkout."""

from importlib.util import find_spec
from importlib.resources import files

import django
from django.conf import settings
from django.core.management import call_command

assert find_spec("ledgerroom") is None
assert find_spec("backroom") is None
for asset in (
    "templates/mailroom/operations.html",
    "templates/mailroom/detail.html",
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

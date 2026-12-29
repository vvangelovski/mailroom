"""Disposable worker for the maintenance inspection crash test. No network."""

import json
import sys
from unittest.mock import patch

BASIC = "fixture:" + "x" * 40
SOURCE = {"tenant": "north", "account": "email", "basic_auth": BASIC}


def main():
    import django
    from django.conf import settings
    from django.core.management import call_command

    config = json.loads(sys.stdin.readline())
    database = config["database"]
    settings.configure(
        SECRET_KEY=config["secret"],
        INSTALLED_APPS=["mailroom"],
        DATABASES={"default": database},
        DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
        MAILROOM_POSTMARK={"lab": SOURCE},
    )
    django.setup()
    if "boundary" in config:
        from .resilience import crash

        crash(config["boundary"])
        raise RuntimeError("Worker did not reach crash point")
    from .providers import World
    from .scenarios import configure

    def submit(session, request, **kwargs):
        # The parent acts as the receiver. Never return an HTTP response.
        assert request.url == "https://api.postmarkapp.com/email"
        payload = json.loads(request.body)
        print(
            json.dumps(payload),
            flush=True,
        )
        sys.stdin.readline()
        raise RuntimeError("Expected the parent to stop this worker")

    with configure(World("ok")), patch("requests.Session.send", submit):
        options = settings.MAILROOM_DESTINATIONS[("north", "email")]["options"]
        options.update(postmark_source="lab", feedback=False)
        if config.get("sender"):
            options.update(
                from_email=config["sender"], recipient=lambda *_: config["recipient"]
            )
        call_command("mailroom_work", limit=1)


if __name__ == "__main__":
    main()

"""One-process loopback demo with an in-memory database and generated credentials."""

import os
import secrets
from pathlib import Path
from wsgiref.simple_server import make_server

import django


def main():
    os.environ["DJANGO_SETTINGS_MODULE"] = "trial.inbox_settings"
    os.environ.pop("MAILROOM_POSTGRES", None)
    from django.conf import settings

    settings.DEBUG = True
    settings.TEMPLATES[0]["DIRS"] = [Path(__file__).parent / "templates"]
    settings.ALLOWED_HOSTS = ["127.0.0.1"]
    settings.SECRET_KEY = secrets.token_hex(32)
    settings.ROOT_URLCONF = "trial.inbox_demo_urls"
    django.setup()
    from django.contrib.auth import get_user_model
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application

    from mailroom.planner import Notification, enqueue
    from mailroom.worker import work

    call_command("migrate", verbosity=0)
    password = secrets.token_urlsafe(18)
    get_user_model().objects.create_user("ada", password=password)
    for i, (title, body) in enumerate(
        [
            (
                "Reservation confirmed",
                "Workstation 4 is yours on Thursday from 10:00 to 11:00.",
            ),
            (
                "Materials ready",
                "Your order is ready for collection at the workshop desk.",
            ),
            (
                "Workshop access renewed",
                "Your membership has been renewed for another year.",
            ),
        ]
    ):
        enqueue(
            tenant="north",
            source="demo",
            event_id=str(i),
            event={"id": i},
            routes=lambda title=title, body=body: [
                Notification(
                    "v1",
                    "inbox",
                    "notify",
                    "ada",
                    {"title": title, "body": body},
                    channel="inbox",
                    topic="updates",
                    default_enabled=True,
                )
            ],
        )
    work()
    with make_server(
        "127.0.0.1", 0, StaticFilesHandler(get_wsgi_application())
    ) as server:
        print(f"http://127.0.0.1:{server.server_port}/login/?next=/inbox/")
        print(f"ada / {password}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()

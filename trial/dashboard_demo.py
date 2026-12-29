"""Loopback-only demo. No provider calls."""

import os
import secrets
from wsgiref.simple_server import make_server

import django


def main():
    os.environ["DJANGO_SETTINGS_MODULE"] = "trial.dashboard_settings"
    os.environ.pop("MAILROOM_POSTGRES", None)
    django.setup()
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Permission
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application

    from mailroom.destinations import Rejected, Retryable
    from mailroom.planner import Notification, Route, enqueue
    from mailroom.worker import work

    if settings.DATABASES["default"]["NAME"] != ":memory:":
        raise RuntimeError("Demo requires in-memory SQLite")
    call_command("migrate", verbosity=0)
    password = secrets.token_urlsafe(18)
    user = get_user_model().objects.create_user(
        "operator", password=password, is_staff=True
    )
    user.user_permissions.add(
        *Permission.objects.filter(
            content_type__app_label="mailroom",
            codename__in=["view_delivery", "change_delivery"],
        )
    )
    for number in range(1, 7):
        enqueue(
            tenant="north",
            source="booking",
            event_id=f"reservation-{number}",
            event={"id": number},
            routes=lambda: [
                Route("v1", account, operation, "member:9", {})
                for account, operation in [
                    ("email", "confirm"),
                    ("CRM", "upsert"),
                    ("partner", "webhook"),
                ]
            ],
        )

    enqueue(
        tenant="north",
        source="booking",
        event_id="newsletter-1",
        event={},
        routes=lambda: [
            Notification(
                "news-v1",
                "email",
                "newsletter",
                "member:9",
                {},
                topic="news",
                channel="email",
            )
        ],
    )

    settings.MAILROOM_ALERTS = {"north": {"holds": 2}}

    def simulate(job):
        if job.account == "CRM" and job.plan.event_id.endswith(("5", "6")):
            raise TimeoutError
        if job.account == "partner" and job.plan.event_id.endswith("5"):
            raise Rejected
        if job.account == "partner" and job.plan.event_id.endswith("6"):
            raise Retryable

    work(simulate)
    with make_server(
        "127.0.0.1", 0, StaticFilesHandler(get_wsgi_application())
    ) as server:
        print(f"http://127.0.0.1:{server.server_port}/ops/mailroom/operations/")
        print(f"operator / {password}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()

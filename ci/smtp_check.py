"""Send only to the disposable local Mailpit container started by mailpit.sh."""

import json
import sys
import time
from http.client import HTTPConnection

import django
from django.conf import settings
from django.core.management import call_command


def messages():
    conn = HTTPConnection("127.0.0.1", int(sys.argv[2]), timeout=3)
    try:
        conn.request("GET", "/api/v1/messages")
        return json.loads(conn.getresponse().read())["total"]
    finally:
        conn.close()


def main():
    settings.configure(
        SECRET_KEY="trial",
        INSTALLED_APPS=["mailroom"],
        DATABASES={
            "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
        },
        EMAIL_HOST="127.0.0.1",
        EMAIL_PORT=int(sys.argv[1]),
        EMAIL_TIMEOUT=5,
        TEMPLATES=[
            {
                "BACKEND": "django.template.backends.django.DjangoTemplates",
                "OPTIONS": {
                    "loaders": [
                        (
                            "django.template.loaders.locmem.Loader",
                            {"receipt": "Booking {{ id }}"},
                        )
                    ]
                },
            }
        ],
        MAILROOM_DESTINATIONS={
            ("north", "email"): {
                "adapter": "mailroom.adapters.Email",
                "options": {
                    "recipient": lambda tenant, target: "demo@example.invalid",
                    "subject": "Receipt",
                    "text": "receipt",
                },
            }
        },
    )
    django.setup()
    from mailroom.planner import Route, enqueue
    from mailroom.worker import work

    call_command("migrate", verbosity=0)
    for index in range(40):
        try:
            assert messages() == 0
            break
        except OSError:
            if index == 39:
                raise
            time.sleep(0.25)
    for _ in range(2):
        enqueue(
            tenant="north",
            source="booking",
            event_id="42",
            event={"id": 42},
            routes=lambda: [Route("v1", "email", "send", "member:9", {"id": 42})],
        )
        work()
    assert messages() == 1
    print("Mailpit received one message after two submissions")


if __name__ == "__main__":
    main()

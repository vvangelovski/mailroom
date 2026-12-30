import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from unittest import skipUnless

from django.db import connection
from django.test import Client, TransactionTestCase, override_settings
from django.urls import path

from mailroom.feedback import receive
from mailroom.models import Attempt, Delivery, Feedback, PolicyChange, PolicyEntry
from mailroom.worker import _claim, _finish, work

from .test_preferences import plan, prefer

urlpatterns = [path("events/<slug:source>/", receive)]
SECRET = b"x" * 32
sources = {
    name: {"tenant": tenant, "account": account, "secret": SECRET}
    for name, tenant, account in [
        ("primary", "north", "smtp"),
        ("other", "south", "smtp"),
        ("wrong", "north", "another"),
    ]
}


@override_settings(ROOT_URLCONF=__name__, MAILROOM_FEEDBACK=sources)
class Relay(TransactionTestCase):
    def setUp(self):
        prefer(True)
        plan()
        self.job = _claim()
        self.token = str(self.job.lease)

    def send(
        self,
        kind="delivered",
        event="event1",
        source="primary",
        age=0,
        secret=SECRET,
        extra=None,
    ):
        body = json.dumps(
            dict(attempt=self.token, event_id=event, kind=kind, **(extra or {}))
        ).encode()
        stamp = str(int(time.time()) - age)
        sig = hmac.digest(secret, f"{stamp}.{source}.".encode() + body, "sha256").hex()
        return (
            Client(enforce_csrf_checks=True)
            .post(
                f"/events/{source}/",
                body,
                content_type="application/json",
                headers={
                    "X-Mailroom-Timestamp": stamp,
                    "X-Mailroom-Signature": "sha256=" + sig,
                },
            )
            .status_code
        )

    def test_confirm(self):
        self.assertEqual(self.send(), 409)
        _finish(self.job, "unknown")
        for source in ("other", "wrong"):
            self.assertEqual(self.send(source=source), 404)
        self.assertEqual(self.send(age=400), 403)
        self.assertEqual(self.send(secret=b"bad"), 403)
        self.assertEqual(self.send(extra={"target": "other"}), 400)
        self.assertEqual(self.send(kind="unknown"), 400)
        self.assertFalse(Feedback.objects.exists())
        self.assertEqual(self.send(), 204)
        self.assertEqual(self.send(), 204)
        self.assertEqual(self.send("complaint"), 409)
        self.assertEqual(Feedback.objects.count(), 1)
        self.assertEqual(Delivery.objects.get().state, "accepted")
        self.assertEqual(Attempt.objects.get().outcome, "confirmed")
        self.assertEqual(work(send=lambda job: self.fail()), {"expired": 0})

    def test_blocks(self):
        _finish(self.job, "accepted")
        plan("second")
        self.assertEqual(self.send("soft_bounce"), 204)
        self.assertFalse(PolicyEntry.objects.filter(kind="block").exists())
        for kind in ("hard_bounce", "complaint"):
            for _ in range(2):
                self.assertEqual(self.send(kind, kind), 204)
        self.assertEqual(self.send("delivered", "late"), 204)
        self.assertEqual(PolicyChange.objects.filter(entry__kind="block").count(), 2)
        self.assertEqual(work(send=lambda job: self.fail())["suppressed"], 1)

    @skipUnless(connection.vendor == "postgresql", "server")
    def test_concurrent(self):
        _finish(self.job, "unknown")

        def replay(_):
            try:
                return self.send()
            finally:
                connection.close()

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(replay, range(8))), [204] * 8)
        self.assertEqual(Feedback.objects.count(), 1)

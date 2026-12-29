"""Explicit integration with the sibling Mailroom verification checkout."""

import json
import os
import subprocess
import sys
from base64 import b64encode
from select import select
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import path
from django.utils import timezone
from jobs.models import Event
from jobs.tests import Fixture, command

from mailroom.api import Notification, enqueue, observe
from mailroom.contrib.postmark import delivery
from mailroom.models import Attempt, Delivery, Feedback
from verification.scenarios import CASES, run
from verification.scenarios import routes as inspection_routes

from .interruption import BASIC, SOURCE


class Inspections(Fixture, TransactionTestCase):
    def submit(self, world):
        def fanout(*, routes, **kwargs):
            payload = routes()[0].payload
            self.assertEqual(payload["action"], "inspect")
            self.assertEqual(payload["job"], self.job.pk)
            return enqueue(
                **kwargs, routes=lambda: inspection_routes(world, payload["event"])
            )

        with patch("jobs.rooms.enqueue", fanout):
            self.accepted(command())
        self.assertEqual(Event.objects.get().job_id, self.job.pk)

    def verify(self, case):
        report = run(case, self.submit)
        self.assertEqual(len(report["deliveries"]), 3)


for case in CASES:
    setattr(Inspections, "test_" + case, lambda self, name=case: self.verify(name))


urlpatterns = [path("postmark/<slug:source>/", delivery)]


@override_settings(MAILROOM_POSTMARK={"lab": SOURCE})
class InspectionProcess(Fixture, TransactionTestCase):
    addresses = None

    def worker(self):
        db = connection.settings_dict
        proc = subprocess.Popen(
            [sys.executable, "-m", "verification.interruption"],
            stdin=subprocess.PIPE,
            env={
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("VERIFY_", "ISOLATION_"))
            },
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(self.stop, proc)
        proc.stdin.write(
            json.dumps(
                dict(
                    database={
                        k: db[k] for k in ("ENGINE", "NAME", "HOST", "USER", "PORT")
                    },
                    secret=settings.SECRET_KEY,
                    **(self.addresses or {}),
                )
            )
            + "\n"
        )
        proc.stdin.flush()
        self.assertTrue(select([proc.stdout], [], [], 20)[0], "worker timed out")
        return proc, proc.stdout.readline()

    @staticmethod
    def stop(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)
        proc.stdin.close()
        proc.stdout.close()

    def begin(self):
        def plan(*, routes, **kwargs):
            payload = routes()[0].payload
            route = Notification(
                "inspection",
                "email",
                "send",
                str(self.lead),
                {"run": str(payload["event"])},
                channel="email",
                topic="inspection",
                default_enabled=True,
            )
            return enqueue(**kwargs, routes=lambda: [route])

        with patch("jobs.rooms.enqueue", plan):
            self.accepted(command())
        self.assertEqual(Event.objects.get().job_id, self.job.pk)
        proc, line = self.worker()
        payload = json.loads(line)
        attempt = Attempt.objects.get()
        self.assertEqual(payload["Metadata"]["mr_attempt"], str(attempt.token))
        self.assertEqual(attempt.outcome, "sending")
        return proc, payload

    def interrupt(self, proc):
        self.stop(proc)
        self.assertLess(proc.returncode, 0)

    def restart(self):
        Delivery.objects.filter(state="sending").update(due=timezone.now())
        proc, line = self.worker()
        self.assertNotIn("Metadata", line, "restart submitted a second message")
        self.assertEqual(proc.wait(timeout=10), 0)
        self.assertEqual(json.loads(line), {"expired": 1})
        self.assertEqual(Attempt.objects.count(), 1)


class WorkerLoss(InspectionProcess):
    def inspect(self):
        proc, payload = self.begin()
        event = {
            "Metadata": payload["Metadata"],
            "Recipient": payload["To"],
            "RecordType": "Delivery",
            "MessageID": str(uuid4()),
        }
        self.interrupt(proc)
        return event

    @override_settings(ROOT_URLCONF=__name__)
    def notify(self, event):
        return self.client.post(
            "/postmark/lab/",
            event,
            content_type="application/json",
            HTTP_AUTHORIZATION="Basic " + b64encode(BASIC.encode()).decode(),
        ).status_code

    def test_callback_after_restart(self):
        event = self.inspect()
        self.restart()
        self.assertEqual(Delivery.objects.get().state, "unknown")
        for _ in range(2):
            self.assertEqual(self.notify(event), 200)
        self.assertEqual(Feedback.objects.count(), 1)
        self.assertEqual(Attempt.objects.get().resolved_by, "mailroom.feedback")
        self.assertEqual(Delivery.objects.get().state, "accepted")

    def test_callback_before_restart(self):
        event = self.inspect()
        self.assertEqual(self.notify(event), 200)
        self.restart()
        self.assertEqual(Delivery.objects.get().state, "accepted")
        self.assertEqual(Attempt.objects.get().diagnostic, "early_feedback")

    def test_missing_callback(self):
        self.inspect()
        self.restart()
        for _ in range(2):
            result = list(observe("north", apply=True))
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["cause"], "lease_expired")
        self.assertEqual(Delivery.objects.get().state, "unknown")
        self.assertEqual(Attempt.objects.count(), 1)

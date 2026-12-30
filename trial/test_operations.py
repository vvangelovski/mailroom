from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib.util import find_spec
from unittest import skipUnless
from unittest.mock import Mock, patch

from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from mailroom.models import Attempt, Delivery, Feedback
from mailroom.operations import decisions, metrics, observe, redact
from mailroom.worker import _claim, _finish, expire, work

from .test_preferences import plan, prefer


class Operations(TransactionTestCase):
    def setUp(self):
        prefer(True)
        plan()
        self.job = _claim()
        _finish(self.job, "unknown")
        self.item = {
            "token": str(self.job.lease),
            "accepted": True,
            "reference": "receipt",
        }

    def test_evidence(self):
        self.assertEqual(metrics("north", 0)["overdue"], 1)
        with self.assertRaises(CommandError):
            call_command("mailroom_ops", "stats", tenant="north", age=0, alert=True)
        self.assertEqual(decisions("north", [self.item], actor="staff"), 1)
        with self.assertRaises(Attempt.DoesNotExist):
            decisions(
                "north",
                [
                    self.item,
                    dict(self.item, token="ffffffff-ffff-ffff-ffff-ffffffffffff"),
                ],
                actor="staff",
                apply=True,
            )
        self.assertEqual(metrics("north")["states"], {"unknown": 1})
        decisions("north", [self.item], actor="staff", apply=True)
        self.assertEqual(Attempt.objects.get().resolved_by, "staff")

    @override_settings(MAILROOM_ALERTS={"north": {"age": 0, "holds": 1, "backlog": 1}})
    def test_account_alerts(self):
        plan("immediate")
        plan("scheduled")
        now = timezone.now()
        Delivery.objects.filter(plan__event_id="scheduled").update(
            not_before=now + timedelta(days=1)
        )
        Delivery.objects.filter(plan__event_id="immediate").update(
            due=now - timedelta(seconds=15)
        )
        report = metrics("north")
        self.assertEqual(report["alerting_accounts"], 1)
        row = report["accounts"][0]
        self.assertEqual(row["alerts"], ["overdue", "holds", "backlog"])
        self.assertEqual(row["backlog"], 1)
        self.assertGreaterEqual(row["backlog_seconds"], 15)
        self.assertEqual(metrics("south")["accounts"], [])
        self.assertEqual(metrics("north", age=3600)["overdue"], 0)
        with self.assertRaises(CommandError):
            call_command("mailroom_ops", "stats", tenant="north", alert=True)
        for invalid in ({"holds": False}, {"failures": -1}, {"typo": 5}, {"age": None}):
            with (
                self.settings(MAILROOM_ALERTS={"north": invalid}),
                self.assertRaises(ValueError),
            ):
                metrics("north")

    def test_manual_audit(self):
        for reason in ("", " ", "x" * 129):
            with self.assertRaises(ValueError):
                decisions(
                    "north",
                    [self.item],
                    actor="staff",
                    apply=True,
                    justification=reason,
                )
        with self.assertRaises(CommandError):
            call_command(
                "mailroom_ops",
                "resolve",
                tenant="north",
                actor="staff",
                file="unused",
                apply=True,
            )
        with self.assertRaises(ValueError):
            decisions("north", [self.item], actor="mailroom.feedback", apply=True)
        self.assertEqual(Delivery.objects.get().state, "unknown")

    def test_dynamic(self):
        adapter = Mock()
        resolver = Mock(return_value={"adapter": lambda: adapter})
        with self.settings(MAILROOM_DESTINATION_RESOLVER=resolver):
            adapter.observed.return_value = False
            self.assertEqual(next(iter(observe("north", apply=True)))["status"], "held")
            adapter.observed.return_value = True
            list(observe("north"))
            self.assertEqual(Delivery.objects.get().state, "unknown")
            list(observe("north", apply=True))
            adapter.send.assert_not_called()
            plan("next")
            self.assertEqual(work()["accepted"], 1)
            resolver.assert_called_with("north", "smtp")
            resolver.return_value = None
            plan("other")
            self.assertEqual(work()["failed"], 1)

    def test_retention(self):
        old = timezone.now() - timedelta(days=8)
        Delivery.objects.update(due=old)
        self.assertEqual(redact("north", days=7, apply=True), 0)
        decisions("north", [self.item], actor="staff", apply=True)
        self.assertEqual(redact("north", days=7), 0)
        Attempt.objects.update(resolved_at=old)
        self.assertEqual(redact("north", days=7), 1)
        self.assertEqual(redact("other", days=7, apply=True), 0)
        self.assertEqual(redact("north", days=7, apply=True), 1)
        self.assertEqual(Delivery.objects.get().payload, {})

    def test_loop(self):
        with (
            patch("mailroom.management.commands.mailroom_work.Event") as event,
            self.settings(MAILROOM_SEND=Mock()),
        ):
            event.return_value.is_set.side_effect = [False, False, True]
            call_command("mailroom_work", loop=True, idle_seconds=1)
            event.return_value.wait.assert_called_once_with(1)

    @skipUnless(find_spec("anymail"), "optional")
    def test_anymail(self):
        from anymail.signals import AnymailTrackingEvent, tracking

        from mailroom.contrib.anymail import connect

        connect(lambda *args: ("north", "smtp", self.job.lease), uid="trial")
        self.addCleanup(tracking.disconnect, dispatch_uid="trial")
        for _ in range(2):
            tracking.send(
                sender=type(self),
                esp_name="trial",
                event=AnymailTrackingEvent(event_type="delivered", event_id="abc"),
            )
        self.assertEqual(Feedback.objects.count(), 1)
        self.assertEqual(Delivery.objects.get().state, "accepted")

    @skipUnless(connection.vendor == "postgresql", "server")
    def test_parallel(self):
        for i in range(80):
            plan(str(i))
        lost = _claim()
        Delivery.objects.filter(pk=lost.pk).update(
            due=timezone.now() - timedelta(seconds=1)
        )
        self.assertEqual(expire(), 1)
        self.assertEqual(_finish(lost, "accepted"), "lost")
        seen = []

        def worker(_):
            try:
                work(lambda job: seen.append(job.pk))
            finally:
                connection.close()

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(worker, range(8)))
        self.assertEqual(len(seen), 79)
        self.assertEqual(len(set(seen)), 79)
        self.assertEqual(metrics("north")["states"], {"unknown": 2, "accepted": 79})

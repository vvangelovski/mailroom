from base64 import b64encode
from unittest.mock import Mock, patch
from uuid import uuid4

from django.test import TransactionTestCase, override_settings
from django.urls import path

from mailroom.contrib.postmark import delivery, metadata
from mailroom.destinations import Retryable
from mailroom.models import Attempt, Delivery, Feedback
from mailroom.operations import metrics, observe
from mailroom.worker import _claim, _finish, reconcile

from .test_preferences import plan, prefer

urlpatterns = [path("<slug:source>/", delivery)]
AUTH = "fixture:" + "a" * 40
CONFIG = {"tenant": "north", "account": "smtp", "basic_auth": AUTH}


@override_settings(
    ROOT_URLCONF=__name__,
    MAILROOM_POSTMARK={"lab": CONFIG, "other": dict(CONFIG, tenant="south")},
)
class Callback(TransactionTestCase):
    def setUp(self):
        prefer(True)
        plan()
        self.job = _claim()
        address = "member@example.org"
        self.event = {
            "RecordType": "Delivery",
            "Recipient": address,
            "MessageID": str(uuid4()),
            "Metadata": metadata("lab", self.job, address),
        }

    def post(self, source="lab", auth=AUTH, **fields):
        return self.client.post(
            "/" + source + "/",
            dict(self.event, **fields),
            content_type="application/json",
            HTTP_AUTHORIZATION="Basic " + b64encode(auth.encode()).decode(),
        ).status_code

    def test_scope(self):
        _finish(self.job, "unknown")
        self.assertEqual(self.post(auth="wrong"), 403)
        self.assertEqual(self.post(source="other"), 400)
        for fields in [
            {"RecordType": "Bounce"},
            {"Recipient": "other"},
            {"MessageID": None},
            {"Metadata": {}},
            {"Metadata": dict(self.event["Metadata"], mr_proof="invalid")},
            {"Metadata": dict(self.event["Metadata"], mr_attempt=str(uuid4()))},
        ]:
            self.assertEqual(self.post(**fields), 400)
        self.assertFalse(Feedback.objects.exists())
        self.assertEqual(Delivery.objects.get().state, "unknown")

    def test_early_and_replay(self):
        self.assertEqual(self.post(), 200)
        self.assertEqual(_finish(self.job, "retry"), "accepted")
        self.assertEqual(self.post(), 200)
        self.assertEqual(self.post(MessageID=str(uuid4())), 409)
        self.assertEqual(Feedback.objects.count(), 1)
        self.assertEqual(metrics("north")["automatic_resolutions"], 1)

    def test_reused_provider_id(self):
        self.assertEqual(self.post(), 200)
        _finish(self.job, "accepted")
        plan("another")
        second = _claim()
        fields = metadata("lab", second, self.event["Recipient"])
        _finish(second, "unknown")
        self.assertEqual(self.post(Metadata=fields), 409)
        self.assertEqual(Attempt.objects.get(token=second.lease).outcome, "unknown")
        self.assertEqual(Feedback.objects.count(), 1)

    def test_stale(self):
        _finish(self.job, "unknown")
        reconcile(
            tenant="north",
            token=self.job.lease,
            accepted=False,
            actor="staff",
            reference="checked",
        )
        self.assertEqual(self.post(), 409)
        self.assertFalse(Feedback.objects.exists())
        stats = metrics("north")
        self.assertEqual(stats["operator_decisions"], 1)
        self.assertEqual(stats["decisions_per_1000"], 1000)
        self.assertGreaterEqual(stats["mean_resolution_ms"], 0)
        self.assertIsNone(metrics("south")["mean_resolution_ms"])

    @override_settings(MAILROOM_OBSERVE_BACKOFF={("north", "smtp"): [1, 2]})
    @patch("mailroom.operations.time.sleep")
    @patch("mailroom.operations.destination")
    def test_budget(self, destination, sleep):
        _finish(self.job, "unknown")
        plan("second")
        _finish(_claim(), "unknown")
        probe = destination.return_value.observed
        probe.side_effect = [
            Retryable("private", after=3),
            Retryable("private", after=4),
        ]
        rows = list(observe("north", apply=True, max_wait=5))
        self.assertEqual([r["probes"] for r in rows], [2, 0])
        self.assertEqual(rows[0]["wait_seconds"], 3)
        self.assertEqual(rows[1]["retry_after"], 4)
        self.assertNotIn("private", str(rows))
        sleep.assert_called_once_with(3)
        destination.return_value.send.assert_not_called()
        self.assertEqual(metrics("north")["states"], {"unknown": 2})

    @override_settings(MAILROOM_OBSERVE_BACKOFF={("north", "smtp"): [1]})
    def test_eventual_receipt(self):
        _finish(self.job, "unknown")
        adapter = Mock()
        adapter.observed.side_effect = [False, False, True]
        with (
            patch("mailroom.operations.destination", return_value=adapter),
            patch("mailroom.operations.time.sleep") as sleep,
        ):
            self.assertEqual(next(observe("north"))["probes"], 1)
            sleep.assert_not_called()
            result = next(observe("north", apply=True, max_wait=1))
            self.assertEqual(result["status"], "confirmed")
            sleep.assert_called_once_with(1)
        self.assertEqual(metrics("north")["automatic_resolutions"], 1)
        adapter.send.assert_not_called()

    @override_settings(MAILROOM_OBSERVE_BACKOFF={("north", "smtp"): [1]})
    def test_callback_during_wait(self):
        _finish(self.job, "unknown")
        adapter = Mock()
        adapter.observed.return_value = False
        with (
            patch("mailroom.operations.destination", return_value=adapter),
            patch("mailroom.operations.time.sleep", side_effect=lambda _: self.post()),
        ):
            row = next(observe("north", apply=True, max_wait=1))
        self.assertEqual(row["status"], "changed")
        self.assertEqual(adapter.observed.call_count, 1)
        self.assertEqual(Delivery.objects.get().state, "accepted")

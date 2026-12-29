from importlib.util import find_spec
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, TransactionTestCase, override_settings

from mailroom.api import Adapter, Receipt, Rejected, Retryable, Uncertain, observe, work
from mailroom.models import Attempt, Delivery, Feedback, PolicyEntry
from mailroom.smtp import send_email

from .test_preferences import plan, prefer


@skipUnless(find_spec("anymail"), "optional")
@override_settings(MAILROOM_CLASSIFY_ANYMAIL=True)
class Backend(SimpleTestCase):
    def test_classification(self):
        from anymail.exceptions import AnymailAPIError, AnymailRecipientsRefused

        with patch("mailroom.smtp.mail.get_connection") as connect:
            send = connect.return_value.send_messages
            for error, expected in [
                (AnymailRecipientsRefused(), Rejected),
                (AnymailAPIError(status_code=422), Rejected),
                (AnymailAPIError(status_code=429), Retryable),
                (AnymailAPIError(status_code=408), Uncertain),
                (AnymailAPIError(status_code=500), Uncertain),
                (AnymailAPIError(), Uncertain),
                (TimeoutError(), Uncertain),
            ]:
                send.side_effect = error
                with self.assertRaises(expected):
                    send_email(None)
            response = SimpleNamespace(status_code=429, headers={"Retry-After": "91"})
            send.side_effect = AnymailAPIError(response=response)
            with self.assertRaises(Retryable) as raised:
                send_email(None)
            self.assertEqual(raised.exception.after, 91)
            with (
                self.settings(MAILROOM_CLASSIFY_ANYMAIL=False),
                self.assertRaises(AnymailAPIError),
            ):
                send_email(None)
            response.headers["Retry-After"] = "invalid"
            with self.assertRaises(Uncertain):
                send_email(None)


class Recovery(TransactionTestCase):
    def setUp(self):
        prefer(True)
        plan()
        self.provider = Mock(spec=["deliver", "lookup_receipt"])
        self.provider.deliver.side_effect = TimeoutError()
        self.enterContext(
            self.settings(
                MAILROOM_DESTINATIONS={
                    ("north", "smtp"): {
                        "adapter": Adapter,
                        "options": {"provider": self.provider},
                    }
                }
            )
        )
        self.assertEqual(work()["unknown"], 1)
        self.attempt = Attempt.objects.get()

    def test_receipt(self):
        key = self.provider.deliver.call_args.args[0].idempotency_key
        for value in [True, None, Receipt("different", "123"), Receipt(key, " ")]:
            self.provider.lookup_receipt.return_value = value
            list(observe("north", apply=True))
            self.assertEqual(Delivery.objects.get().state, "unknown")
        self.provider.lookup_receipt.return_value = Receipt(key, "provider-123")
        self.assertEqual(list(observe("south", apply=True)), [])
        self.assertEqual(next(observe("north"))["status"], "confirmed")
        self.assertEqual(Delivery.objects.get().state, "unknown")
        list(observe("north", apply=True))
        self.attempt.refresh_from_db()
        self.assertEqual(self.attempt.resolution, "provider-123")
        self.assertEqual(self.attempt.outcome, "confirmed")
        self.assertEqual(list(observe("north", apply=True)), [])
        self.provider.deliver.assert_called_once()

    @skipUnless(find_spec("anymail"), "optional")
    def test_tracking(self):
        from anymail.signals import AnymailTrackingEvent, tracking

        from mailroom.contrib.anymail import connect

        connect(lambda *args: ("north", "smtp", self.attempt.token), uid="recovery")
        self.addCleanup(tracking.disconnect, dispatch_uid="recovery")

        def signal(kind, reason=None):
            event = AnymailTrackingEvent(
                event_type=kind, event_id=f"{kind}-{reason}", reject_reason=reason
            )
            tracking.send(sender=type(self), esp_name="trial", event=event)

        for reason in (None, "timed_out", "other", "bounced"):
            signal("bounced", reason)
        self.assertFalse(PolicyEntry.objects.filter(kind="block").exists())
        signal("delivered")
        signal("delivered")
        signal("sent")
        signal("deferred")
        self.assertEqual(Delivery.objects.get().state, "accepted")
        self.assertEqual(Feedback.objects.count(), 7)
        signal("bounced", "invalid")
        self.assertTrue(PolicyEntry.objects.filter(kind="block").exists())

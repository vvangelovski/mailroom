from unittest.mock import Mock, patch

from django.test import RequestFactory, TransactionTestCase

from mailroom.adapters import Webhook
from mailroom.models import Delivery, PendingEvent, Plan
from mailroom.planner import Route
from mailroom.receiver import pending, process, stage, stage_webhook
from mailroom.worker import work

SCOPE = {"tenant": "north", "source": "orders"}
EVENT = {**SCOPE, "identity": "42"}
BODY = b'{"order":42}'


class TransactionalInbox(TransactionTestCase):
    def test_rollback_retry_and_duplicate(self):
        receipt, created = stage(**EVENT, body=BODY)
        self.assertTrue(created)
        self.assertEqual(stage(**EVENT, body=BODY), (receipt, False))
        with self.assertRaises(ValueError):
            stage(**EVENT, body=b"{}")

        def bad(data):
            stage(**{**EVENT, "identity": "business-write"}, body=BODY)
            return [Route("v1", "api", "post", "42", {"bad": object()})]

        with self.assertRaises(TypeError):
            process(**EVENT, handle=bad)
        self.assertFalse(Plan.objects.exists())
        self.assertEqual(pending(**SCOPE), [(receipt.pendingevent.pk, "42")])
        self.assertEqual(PendingEvent.objects.get().payload, {"order": 42})
        handler = Mock(
            return_value=[
                Route("v1", name, "post", "42", {}) for name in ("crm", "partner")
            ]
        )
        plan = process(**EVENT, handle=handler)
        self.assertEqual(plan, process(**EVENT, handle=handler))
        handler.assert_called_once_with({"order": 42})
        self.assertEqual(plan.deliveries.count(), 2)
        self.assertIsNone(PendingEvent.objects.get().payload)
        self.assertFalse(pending(**SCOPE))
        self.assertFalse(stage(**EVENT, body=BODY)[1])
        self.assertEqual(work(send=lambda job: None)["accepted"], 2)
        self.assertEqual(Delivery.objects.count(), 2)

    def test_isolation(self):
        stage(**EVENT, body=BODY)
        other = {**EVENT, "tenant": "south"}
        with self.assertRaises(PendingEvent.DoesNotExist):
            process(**other, handle=Mock())
        stage(**other, body=BODY)
        self.assertNotEqual(
            process(**EVENT, handle=lambda data: []),
            process(**other, handle=lambda data: []),
        )

    @patch("mailroom.adapters.request")
    def test_signed_stage(self, request):
        Webhook(url="https://example.org", secret="secret").send(
            Mock(payload={"order": 42}), "a" * 64
        )
        _, _, headers, body, _ = request.call_args.args
        req = RequestFactory().post(
            "/", body, content_type="application/json", headers=headers
        )
        receipt, created = stage_webhook(req, **SCOPE, secret="secret")
        self.assertTrue(created)
        self.assertEqual(receipt.pendingevent.payload, {"order": 42})
        self.assertFalse(Plan.objects.exists())

import json
from unittest.mock import Mock, patch

from django.core import mail
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TransactionTestCase, override_settings

from mailroom.adapters import REST, Webhook
from mailroom.conformance import verify_replay
from mailroom.controls import Controlled, maintain, preview, timeline
from mailroom.destinations import Rejected, Retryable, Uncertain, key
from mailroom.email import Resend
from mailroom.models import Delivery, InboundReceipt, Plan, Spend
from mailroom.planner import Route, enqueue
from mailroom.receiver import receive, webhook
from mailroom.worker import work

EVENT = {"tenant": "t", "source": "order", "event_id": "a"}


def routes():
    return [Route("v1", "api", "create", "x", {"a": 1})]


def create():
    return enqueue(**EVENT, event={}, routes=routes).deliveries.get()


@override_settings(
    EMAIL_BACKEND="mailroom.email.QueueBackend",
    MAILROOM_EMAIL={
        "sender": "a@example.org",
        "account": "m",
        "tenant": "t",
        "topic": "news",
        "default_enabled": True,
    },
    MAILROOM_DESTINATIONS={
        ("t", "m"): {"adapter": Resend, "options": {"token": "fake"}}
    },
)
class Integrations(TransactionTestCase):
    @patch("mailroom.adapters.request", return_value=b'{"id":"msg"}')
    def test_resend(self, request):
        self.assertEqual(
            mail.send_mail(
                "Hi",
                "text",
                "a@example.org",
                ["b@example.org"],
                html_message="<b>Hi</b>",
            ),
            1,
        )
        request.assert_not_called()
        self.assertEqual(work()["accepted"], 1)
        job = Delivery.objects.get()
        url, _method, headers, body, _ = request.call_args.args
        self.assertEqual(url, "https://api.resend.com/emails")
        self.assertEqual(headers["Idempotency-Key"], key(job))
        self.assertEqual(json.loads(body)["html"], "<b>Hi</b>")
        self.assertEqual(
            [
                e[1]
                for e in timeline(
                    tenant="t", source=job.plan.source, event_id=job.plan.event_id
                )
            ],
            ["planned", "started", "accepted"],
        )
        self.assertEqual(maintain("t", retention_days=10)["payloads"], 0)

    @patch("mailroom.adapters.request", return_value=b"{}")
    def test_unknown(self, request):
        mail.send_mail("Hi", "text", "a@example.org", ["b@example.org"])
        work()
        work()
        self.assertEqual(Delivery.objects.get().state, "unknown")
        request.assert_called_once()

    @patch("mailroom.adapters.request")
    def test_rest(self, request):
        job = create()
        rest = REST(
            url="https://example.org/orders",
            method="PUT",
            operation="create",
            token="test",
        )
        rest.send(job, key(job))
        self.assertEqual(request.call_args.args[1], "PUT")
        self.assertEqual(request.call_args.args[2]["Authorization"], "Bearer test")
        job.operation = "delete"
        with self.assertRaises(Rejected):
            rest.send(job, key(job))
        request.assert_called_once()
        with self.assertRaises(Rejected):
            REST(url="http://example.org", operation="create")

    @patch("mailroom.adapters.request")
    def test_signed(self, request):
        job = create()
        Webhook(url="https://example.org", secret="abc").send(job, key(job))
        _, _, headers, body, _ = request.call_args.args
        req = RequestFactory().post(
            "/", body, content_type="application/json", headers=headers
        )
        handle = Mock()
        args = {"tenant": "t", "source": "s", "handle": handle}
        with self.assertRaises(PermissionDenied):
            webhook(req, secret="wrong", **args)
        self.assertTrue(webhook(req, secret="abc", **args))
        self.assertFalse(webhook(req, secret="abc", **args))
        handle.assert_called_once_with(job.payload)
        with self.assertRaises(ValueError):
            receive(**args, identity=key(job), body=b"{}")

    def test_rollback(self):
        def bad(data):
            create()
            raise RuntimeError

        with self.assertRaises(RuntimeError):
            receive(tenant="t", source="s", identity="i", body=b"{}", handle=bad)
        self.assertFalse(Plan.objects.exists())
        self.assertFalse(InboundReceipt.objects.exists())

    def test_controls(self):
        self.assertEqual(
            preview(**EVENT, routes=routes, prices={"api": 2})[0]["units"], 2
        )
        self.assertFalse(Plan.objects.exists())
        job = create()
        job.attempts = 1
        primary, backup = Mock(), Mock()
        options = {
            "versions": {"v1": primary},
            "standby": {"v1": backup},
            "daily_limit": 4,
            "units": 2,
        }
        primary.send.side_effect = Uncertain()
        with self.assertRaises(Uncertain):
            Controlled(**options).send(job, key(job))
        backup.send.assert_not_called()
        controlled = Controlled(**options, available=lambda job: False)
        controlled.send(job, key(job))
        with self.assertRaises(Retryable):
            controlled.send(job, key(job))
        backup.send.assert_called_once()
        self.assertEqual(Spend.objects.get().units, 4)
        job.rule = "v2"
        with self.assertRaises(Rejected):
            controlled.send(job, key(job))

    def test_replay(self):
        seen = set()

        def send(job, identity):
            if identity not in seen:
                seen.add(identity)
                raise Uncertain()

        verify_replay(lambda: (Mock(send=send), lambda: len(seen)), create())

    def test_configuration_and_command(self):
        from io import StringIO

        from django.core.management import call_command

        from mailroom.checks import configuration

        self.assertEqual(configuration(), [])
        out = StringIO()
        call_command("mailroom_maintain", "t", "--retention-days", "30", stdout=out)
        self.assertFalse(json.loads(out.getvalue())["apply"])

    def test_multipart_local(self):
        from mailroom.email import PlainText

        mail.send_mail(
            "Hi",
            "text",
            "a@example.org",
            ["b@example.org"],
            html_message="<i>Hello</i>",
        )
        with self.settings(
            MAILROOM_DESTINATIONS={
                ("t", "m"): {
                    "adapter": PlainText,
                    "options": {
                        "backend": "django.core.mail.backends.locmem.EmailBackend"
                    },
                }
            }
        ):
            work()
        self.assertEqual(mail.outbox[0].alternatives[0][0], "<i>Hello</i>")

    def test_preview_skips_suppressed(self):
        from mailroom.planner import Notification

        renderer = Mock(return_value="demo")

        def notifications():
            return [
                Notification(
                    "v1", "api", "send", "x", {}, channel="email", topic="news"
                )
            ]

        opts = {"prices": {"api": 3}, "renderers": {"api": renderer}}
        suppressed = preview(**EVENT, routes=notifications, **opts)[0]
        self.assertEqual(suppressed["state"], "suppressed")
        self.assertEqual(suppressed["units"], 0)
        renderer.assert_not_called()
        self.assertEqual(preview(**EVENT, routes=routes, **opts)[0]["rendered"], "demo")

    def test_stale_webhook(self):
        req = RequestFactory().post(
            "/",
            b"{}",
            content_type="application/json",
            headers={"Idempotency-Key": "a" * 64, "X-Mailroom-Timestamp": "1"},
        )
        with self.assertRaises(PermissionDenied):
            webhook(req, secret="s", source="s", tenant="t", handle=Mock())
        self.assertFalse(InboundReceipt.objects.exists())

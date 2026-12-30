import hashlib
import hmac
import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from django.core import mail
from django.core.management import call_command
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from mailroom.destinations import Retryable
from mailroom.models import Attempt, Delivery, Window
from mailroom.planner import Route, enqueue
from mailroom.worker import work


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls.append((self.path, self.headers, body))
        data = json.loads(body)
        if self.path == "/notify":
            self.send_response(204)
            self.end_headers()
            return
        if self.path.endswith("/read"):
            rows = [{"properties": self.server.contact}] if self.server.contact else []
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                json.dumps({"status": "COMPLETE", "results": rows}).encode()
            )
            return
        if self.server.throttle:
            self.server.throttle = False
            self.send_response(429)
            self.send_header("Retry-After", "30")
            self.end_headers()
            return
        item = data["inputs"][0]
        self.server.contact = {item["idProperty"]: item["id"], **item["properties"]}
        # Simulate loss of the HTTP response after committing the CRM write.
        self.close_connection = True


def plan(name, routes, tenant="north"):
    return enqueue(
        tenant=tenant,
        source="bookings",
        event_id=name,
        event={"name": name},
        routes=lambda: routes,
    )


def contact(revision):
    return Route(
        "v1",
        "crm",
        "upsert",
        "member:9",
        {"revision": revision, "properties": {"last_booking": "42"}},
    )


def advance():
    Delivery.objects.update(due=timezone.now())
    Window.objects.update(available=timezone.now())


@override_settings(
    TEMPLATES=[
        {
            "BACKEND": "django.template.backends.django.DjangoTemplates",
            "OPTIONS": {
                "loaders": [
                    (
                        "django.template.loaders.locmem.Loader",
                        {"text": "Booking {{ id }}", "html": "<b>{{ id }}</b>"},
                    )
                ]
            },
        }
    ]
)
class Adapters(TransactionTestCase):
    def test_three_destinations(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        self.addCleanup(server.server_close)
        server.calls = []
        server.contact = {}
        server.throttle = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        def local(host, port, timeout):
            self.assertIn(host, ["api.hubapi.com", "partner.invalid"])
            return http.client.HTTPConnection(*server.server_address, timeout=timeout)

        registry = {
            ("north", "email"): {
                "adapter": "mailroom.adapters.Email",
                "options": {
                    "recipient": lambda tenant, target: "demo@example.invalid",
                    "subject": "Confirmed",
                    "text": "text",
                    "html": "html",
                    "feedback": True,
                },
            },
            ("north", "crm"): {
                "adapter": "mailroom.adapters.HubSpot",
                "options": {
                    "identity": "external_id",
                    "revision": "revision",
                    "properties": ["last_booking"],
                    "token": "private",
                },
            },
            ("north", "partner"): {
                "adapter": "mailroom.adapters.Webhook",
                "options": {
                    "url": "https://partner.invalid/notify",
                    "secret": "demo",
                    "headers": {"X-Client": "north"},
                },
            },
        }
        routes = [
            Route("v1", "email", "confirm", "member:9", {"id": 42}),
            contact(2),
            Route("v1", "partner", "notify", "desk", {"id": 42}),
        ]
        with (
            self.settings(MAILROOM_DESTINATIONS=registry),
            patch("http.client.HTTPSConnection", local),
        ):
            plan("confirm", routes)
            call_command("mailroom_work")
            self.assertEqual(Delivery.objects.get(account="crm").state, "retry")
            self.assertGreater(
                (
                    Window.objects.get(account="crm").available - timezone.now()
                ).total_seconds(),
                20,
            )
            plan("confirm", routes)
            self.assertEqual(work(), {"expired": 0})
            advance()
            self.assertEqual(work()["accepted"], 1)
            self.assertTrue(Attempt.objects.filter(diagnostic="observed").exists())
            plan("older", [contact(1)])
            self.assertEqual(work()["failed"], 1)
            plan("wrong-tenant", routes, tenant="south")
            self.assertEqual(work()["failed"], 3)
        self.assertEqual(len(mail.outbox), 1)
        token = mail.outbox[0].extra_headers["X-Mailroom-Attempt"]
        self.assertTrue(
            Attempt.objects.filter(
                token=token, delivery__account="email", outcome="accepted"
            ).exists()
        )
        self.assertEqual(mail.outbox[0].body, "Booking 42")
        self.assertEqual(mail.outbox[0].alternatives[0][0], "<b>42</b>")
        self.assertEqual(server.contact["revision"], "2")
        self.assertEqual(server.contact["external_id"], '["north","member:9"]')
        self.assertEqual(
            sum(path.endswith("/upsert") for path, _, _ in server.calls), 2
        )
        [(_path, headers, body)] = [c for c in server.calls if c[0] == "/notify"]
        self.assertIsNone(headers.get("Authorization"))
        self.assertEqual(headers["X-Client"], "north")
        prefix = f"{headers['X-Mailroom-Timestamp']}.{headers['Idempotency-Key']}."
        digest = hmac.new(b"demo", prefix.encode() + body, hashlib.sha256).hexdigest()
        self.assertEqual(headers["X-Mailroom-Signature"], "sha256=" + digest)
        self.assertNotIn("private", str(list(Attempt.objects.values())))

    def test_custom_policy_and_stable_key(self):
        keys = []

        class Busy:
            def send(self, job, key):
                keys.append(key)
                raise Retryable()

        with self.settings(
            MAILROOM_DESTINATIONS={
                ("north", "crm"): {"adapter": Busy, "policy": {"attempts": 2}}
            }
        ):
            plan("one", [contact(1)])
            self.assertEqual(work()["retry"], 1)
            advance()
            self.assertEqual(work()["failed"], 1)
        self.assertEqual(keys[0], keys[1])

    def test_debug_and_spacing(self):
        with self.settings(
            MAILROOM_DESTINATIONS={
                ("north", "crm"): {
                    "adapter": "mailroom.adapters.Debug",
                    "policy": {"spacing": 30},
                }
            }
        ):
            plan("one", [contact(1)])
            plan("two", [contact(2)])
            with self.assertLogs("mailroom.debug") as logs:
                self.assertEqual(work()["accepted"], 1)
            self.assertNotIn("last_booking", str(logs.output))
            advance()
            self.assertEqual(work()["accepted"], 1)

    def test_unobserved_write_never_retries(self):
        class MissingReply:
            def send(self, job, key):
                raise ConnectionError("lost reply with private details")

            def observed(self, job):
                raise Retryable("read also failed")

        with self.settings(
            MAILROOM_DESTINATIONS={("north", "crm"): {"adapter": MissingReply}}
        ):
            plan("one", [contact(1)])
            self.assertEqual(work()["unknown"], 1)
            advance()
            self.assertEqual(work(), {"expired": 0})
            self.assertEqual(Attempt.objects.get().diagnostic, "unconfirmed")

    def test_hubspot_success_and_field_allowlist(self):
        registry = {
            ("north", "crm"): {
                "adapter": "mailroom.adapters.HubSpot",
                "options": {
                    "identity": "external_id",
                    "revision": "revision",
                    "properties": ["last_booking"],
                    "token": "private",
                },
            }
        }
        with (
            self.settings(MAILROOM_DESTINATIONS=registry),
            patch(
                "mailroom.adapters.request",
                side_effect=[
                    b'{"status":"COMPLETE","results":[],"errors":[{"category":"OBJECT_NOT_FOUND"}]}',
                    b'{"status":"COMPLETE","results":[{"id":"9"}]}',
                ],
            ) as request,
        ):
            plan("one", [contact(1)])
            self.assertEqual(work()["accepted"], 1)
            invalid = contact(2)
            invalid.payload["properties"]["email"] = "unexpected@example.invalid"
            plan("two", [invalid])
            self.assertEqual(work()["failed"], 1)
            self.assertEqual(request.call_count, 2)

    def test_webhook_refuses_plaintext(self):
        registry = {
            ("north", "crm"): {
                "adapter": "mailroom.adapters.Webhook",
                "options": {"url": "http://example.invalid", "secret": "demo"},
            }
        }
        with (
            self.settings(MAILROOM_DESTINATIONS=registry),
            patch("http.client.HTTPSConnection") as transport,
        ):
            plan("one", [contact(1)])
            self.assertEqual(work()["failed"], 1)
            transport.assert_not_called()

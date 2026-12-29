"""No credentials, DNS, outbound connections or persistent databases."""

import http.client
import json
import os
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

import requests
from django.test import TransactionTestCase

from .providers import PropertyCheckError, Response, Sandbox, World
from .report import summarize
from .scenarios import CASES, SMOKE, run

ENV = {
    "VERIFY_HUBSPOT_TOKEN": "fake-crm",
    "VERIFY_POSTMARK_TOKEN": "fake-post",
    "VERIFY_HUBSPOT_ID": "100",
    "VERIFY_POSTMARK_ID": "101",
    "VERIFY_SENDER": "test@example.org",
}
HUB = {"portalId": 100, "accountType": "DEVELOPER_TEST"}
UNIQUE = {"name": "mr_external_id", "hasUniqueValue": True}
POST = {"ID": 101, "DeliveryType": "Sandbox"}


class Safeguards(TransactionTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENV, clear=True))
        self.network = self.enterContext(
            patch("socket.getaddrinfo", side_effect=AssertionError("Network access"))
        )

    def tearDown(self):
        self.network.assert_not_called()

    def test_account_guards(self):
        for hub, post in (
            (dict(HUB, accountType="STANDARD"), POST),
            (dict(HUB, portalId=99), POST),
            (HUB, dict(POST, DeliveryType="Live")),
            (HUB, dict(POST, ID=111)),
            (HUB, {}),
        ):
            with (
                patch.object(Sandbox, "get", side_effect=[hub, post]),
                self.assertRaises(AssertionError),
            ):
                Sandbox()
        with patch.object(Sandbox, "get", side_effect=[HUB, POST, UNIQUE]):
            live = Sandbox()
        live.current_run = "check"
        live.reserve_write("crm")
        with self.assertRaises(AssertionError):
            live.reserve_write("crm")
        live.remaining = 0
        with self.assertRaises(AssertionError):
            live.spend()

    def test_unique_property_required_before_writes(self):
        for prop in (
            {"name": "mr_external_id"},
            dict(UNIQUE, hasUniqueValue=False),
            dict(UNIQUE, hasUniqueValue="true"),
            dict(UNIQUE, hasUniqueValue=1),
            dict(UNIQUE, name="other"),
            dict(UNIQUE, archived=True),
            None,
            requests.Timeout("private response"),
        ):
            with (
                self.subTest(prop=prop),
                patch.object(Sandbox, "get", side_effect=[HUB, POST, prop]),
                patch.object(Sandbox, "reserve_write") as write,
                self.assertRaisesRegex(PropertyCheckError, "mr_external_id") as caught,
            ):
                Sandbox()
            write.assert_not_called()
            self.assertNotIn("private response", str(caught.exception))

    def test_transport_preserves_real_tls_constructor(self):
        original = http.client.HTTPSConnection
        with World("ok").install():
            self.assertIs(http.client.HTTPSConnection, original)
            original("api.hubapi.com").close()

    def test_refusal_diagnostics(self):
        with (
            patch.object(FakeService, "refuse", True),
            self.assertRaises(AssertionError),
        ):
            self.sandbox("ok")
        evidence = self.live.last_evidence
        self.assertIn(
            {"operation": "postmark_send", "status": 422, "error_code": 400},
            evidence["responses"],
        )
        self.assertNotIn("private", json.dumps(evidence))

    def test_wrong_sandbox_domain_refused(self):
        with patch.object(Sandbox, "get", side_effect=[HUB, POST, UNIQUE]):
            live = Sandbox()
        world = World("ok", live)
        request = requests.Request(
            "POST",
            "https://api.postmarkapp.com/email",
            json={"To": "inspection@example.com"},
        ).prepare()
        with self.assertRaisesRegex(AssertionError, "Wrong recipients"):
            world.postmark(None, request)
        self.assertFalse(live.writes)

    def test_bad_webhook(self):
        world = World("ok")
        with self.assertRaises(AssertionError):
            world.webhook(
                b"{}",
                {
                    "Idempotency-Key": "id",
                    "X-Mailroom-Timestamp": "1",
                    "X-Mailroom-Signature": "bad",
                },
            )
        self.assertFalse(world.effects)

    def test_timeout_after_lag(self):
        original = FakeService.send
        failures = [422, "timeout"]

        def send(service, session, request, **options):
            if "/outbound/" in request.url and failures:
                if failures.pop(0) == "timeout":
                    raise requests.ReadTimeout("sensitive")
                service.lookup_statuses = [422]
            return original(service, session, request, **options)

        with patch.object(FakeService, "send", send), patch("verification.reads.sleep"):
            self.sandbox("lost_reply")
        self.assertEqual(self.live.timeouts[0]["operation"], "postmark_details")
        self.assertEqual(self.live.last_evidence["calls"]["email"], 1)
        self.assertNotIn("sensitive", json.dumps(self.live.timeouts))

    def test_unavailable_contact(self):
        original = FakeService.send

        def send(service, session, request, **options):
            if "/objects/contacts/" in request.url:
                raise requests.ReadTimeout("sensitive")
            return original(service, session, request, **options)

        with (
            patch.object(FakeService, "send", send),
            patch("verification.reads.sleep"),
            self.assertRaises(requests.ReadTimeout),
        ):
            self.sandbox("lost_reply")
        self.assertEqual([r["retry"] for r in self.live.timeouts], [True, False])
        self.assertEqual(self.live.timeouts[-1]["operation"], "hubspot_contact")
        self.assertEqual(self.live.last_evidence["calls"]["crm"], 1)

    def test_hubspot_batch_read_timeout(self):
        original = FakeService.request
        failed = []

        def request(service, method, path, body, headers):
            if path.endswith("/read") and not failed:
                failed.append(True)
                raise TimeoutError
            return original(service, method, path, body, headers)

        with (
            patch.object(FakeService, "request", request),
            patch("verification.reads.sleep"),
        ):
            self.sandbox("lost_reply")
        self.assertEqual([t["operation"] for t in self.live.timeouts], ["hubspot_read"])
        self.assertEqual(self.live.last_evidence["calls"]["crm"], 1)

    def test_no_timeout_retry_for_email(self):
        original = FakeService.send
        sends = []

        def send(service, session, request, **options):
            result = original(service, session, request, **options)
            if request.url.endswith("/email"):
                sends.append(True)
                raise requests.ReadTimeout("secret")
            return result

        with (
            patch.object(FakeService, "send", send),
            self.assertRaises((AssertionError, requests.ReadTimeout)),
        ):
            self.sandbox("ok")
        self.assertEqual(len(sends), 1)
        self.assertEqual(self.live.timeouts, [])
        self.assertEqual(self.live.last_evidence["states"]["email"], "unknown")

    def test_last_read_credit(self):
        with patch.object(Sandbox, "get", side_effect=[HUB, POST, UNIQUE]):
            live = Sandbox()
        live.remaining = 1
        with (
            patch(
                "verification.providers.SEND", side_effect=requests.ReadTimeout
            ) as send,
            self.assertRaises(requests.ReadTimeout),
        ):
            live.get("https://example.org", live.hub)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(live.timeouts[-1]["remaining_requests"], 0)

    def test_delayed_details(self):
        with patch.object(FakeService, "lookup_statuses", [404, 422]):
            self.sandbox("ok")
        self.assertEqual(self.live.last_evidence["calls"]["email_lookup"], 3)
        self.assertEqual(self.live.last_evidence["calls"]["email"], 1)

    def test_details_unauthorized(self):
        self.check_failed_lookup(401, 1)

    def test_details_exhausted(self):
        self.check_failed_lookup(422, 4)

    def check_failed_lookup(self, status, count):
        with (
            patch.object(FakeService, "lookup_statuses", [status] * 5),
            self.assertRaisesRegex(
                AssertionError, "Sandbox lookup failed|Postmark details unavailable"
            ),
        ):
            self.sandbox("ok")
        evidence = self.live.last_evidence
        self.assertEqual(evidence["calls"]["email_lookup"], count)
        self.assertEqual(evidence["calls"]["email"], 1)
        self.assertNotIn("private", json.dumps(evidence))
        self.assertEqual(evidence["responses"][-1]["status"], status)

    def test_corrupt_readback(self):
        with (
            patch.object(FakeService, "wrong", True),
            self.assertRaisesRegex(AssertionError, "Mismatched email"),
        ):
            self.sandbox("ok")

    def sandbox(self, case):
        service = FakeService()
        with (
            patch("verification.providers.SEND", service.send),
            patch("verification.providers.CONNECT", service.connect),
            patch("verification.scenarios.sleep"),
        ):
            live = self.live = Sandbox()
            report = run(case, sandbox=live)
        self.assertLess(live.remaining, 46)
        self.assertEqual(len(service.messages), 1)
        self.assertEqual(len(service.contacts), 1)
        self.assertNotIn("fake-", json.dumps(report))
        self.assertEqual(summarize([report])["holds"], 0)

    def simulated(self, case):
        with (
            patch("verification.providers.SEND") as send,
            patch("verification.providers.CONNECT") as connect,
        ):
            result = run(case)
            send.assert_not_called()
            connect.assert_not_called()
        self.assertEqual(len(result["deliveries"]), 3)


class FakeService:
    """Second fixture below both network clients, exercising sandbox code paths."""

    wrong = False
    refuse = False
    lookup_statuses = None

    def __init__(self):
        self.messages = {}
        self.contacts = {}

    def send(self, session, request, **options):
        if options["allow_redirects"] is not False:
            raise AssertionError("redirects")
        url = request.url
        if url.endswith("/details") and "/account-info/" in url:
            data = HUB
        elif url == "https://api.hubapi.com/crm/v3/properties/contacts/mr_external_id":
            data = UNIQUE
        elif url.endswith("/server"):
            data = POST
        elif url.endswith("/email"):
            mid = str(uuid4())
            payload = json.loads(request.body)
            if payload["To"] != "inspection@example.org":
                raise AssertionError(
                    "Expected a synthetic recipient on the sender domain"
                )
            data = {
                "ErrorCode": 0,
                "MessageID": mid,
                "Message": "OK",
                "To": payload["To"],
            }
            self.messages[mid] = dict(
                data, Subject="wrong" if self.wrong else payload["Subject"]
            )
        elif "/outbound/" in url:
            data = self.messages[url.split("/")[-2]]
        else:
            parts = urlsplit(url)
            query = parse_qs(parts.query)
            if query.get("idProperty") != [
                "mr_external_id"
            ] or "mr_external_id" not in query["properties"][0].split(","):
                raise AssertionError("Wrong contact lookup property")
            identity = unquote(parts.path.split("/")[-1])
            data = {"properties": self.contacts[identity]}
        response = requests.Response()
        response.status_code = 200
        if "/outbound/" in url and self.lookup_statuses:
            response.status_code = self.lookup_statuses.pop(0)
            data = {"ErrorCode": 701, "Message": "private"}
        if self.refuse and url.endswith("/email"):
            response.status_code = 422
            data = {"ErrorCode": 400, "Message": "private"}
        response._content = json.dumps(data).encode()
        return response

    def connect(self, host, timeout):
        return self

    def request(self, method, path, body, headers):
        payload = json.loads(body)
        item = payload["inputs"][0]
        selector = item if path.endswith("/upsert") else payload
        if selector.get("idProperty") != "mr_external_id":
            raise AssertionError("Wrong HubSpot batch identity")
        self.identity = item["id"]
        if path.endswith("/upsert"):
            self.contacts[self.identity] = {
                "mr_external_id": self.identity,
                **item["properties"],
            }

    def getresponse(self):
        rows = (
            [{"id": "42", "properties": self.contacts[self.identity]}]
            if self.identity in self.contacts
            else []
        )
        return Response(
            200, json.dumps({"status": "COMPLETE", "results": rows}).encode()
        )

    def close(self):
        pass


for name in CASES:
    setattr(
        Safeguards,
        "test_simulated_" + name,
        lambda self, case=name: self.simulated(case),
    )
for name in SMOKE:
    setattr(
        Safeguards, "test_sandbox_" + name, lambda self, case=name: self.sandbox(case)
    )

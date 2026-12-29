"""No credentials, DNS, outbound connections or persistent databases."""

import json
import os
from unittest.mock import patch
from urllib.parse import unquote
from uuid import uuid4

import requests
from django.test import TransactionTestCase

from .providers import Response, Sandbox, World
from .report import summarize
from .scenarios import CASES, SMOKE, run

ENV = {
    "VERIFY_HUBSPOT_TOKEN": "fake-crm",
    "VERIFY_POSTMARK_TOKEN": "fake-post",
    "VERIFY_HUBSPOT_ID": "100",
    "VERIFY_POSTMARK_ID": "101",
    "VERIFY_SENDER": "test@example.com",
}
HUB = {"portalId": 100, "accountType": "DEVELOPER_TEST"}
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
        with patch.object(Sandbox, "get", side_effect=[HUB, POST]):
            live = Sandbox()
        live.current_run = "check"
        live.reserve_write("crm")
        with self.assertRaises(AssertionError):
            live.reserve_write("crm")
        live.remaining = 0
        with self.assertRaises(AssertionError):
            live.spend()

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
            live = Sandbox()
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

    def __init__(self):
        self.messages = {}
        self.contacts = {}

    def send(self, session, request, **options):
        if options["allow_redirects"] is not False:
            raise AssertionError("redirects")
        url = request.url
        if url.endswith("/details") and "/account-info/" in url:
            data = HUB
        elif url.endswith("/server"):
            data = POST
        elif url.endswith("/email"):
            mid = str(uuid4())
            payload = json.loads(request.body)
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
            identity = unquote(url.split("?")[0].split("/")[-1])
            data = {"properties": self.contacts[identity]}
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(data).encode()
        return response

    def connect(self, host, timeout):
        return self

    def request(self, method, path, body, headers):
        item = json.loads(body)["inputs"][0]
        self.identity = item["id"]
        if path.endswith("/upsert"):
            self.contacts[self.identity] = {
                "mr_identity": self.identity,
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

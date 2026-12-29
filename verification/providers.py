"""Exercise real provider encoders at their network boundaries in a single process."""

import hashlib
import hmac
import http.client
import json
import os
import time
from collections import Counter
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

import requests
from django.core.validators import validate_email

from mailroom.adapters import HubSpot

from .reads import bounded_read

CONNECT = http.client.HTTPSConnection
SEND = requests.Session.send
HOOK_SECRET = "synthetic-benchmark-only"
RECIPIENT = "inspection@example.com"


class Stopped(BaseException):
    """Exit the attempt before the worker can record the response."""


def require(condition, message):
    if not condition:
        raise AssertionError(message)


class PropertyCheckError(Exception):
    """Fixed diagnostics safe to include in sandbox reports."""


class Sandbox:
    """Credentials never enter the report. Limit applies across the entire run."""

    def __init__(self, *, timeouts=None):
        self.remaining = 48
        self.timeouts = [] if timeouts is None else timeouts
        self.current_run = None
        self.writes = set()
        self.token = os.environ["VERIFY_HUBSPOT_TOKEN"]
        self.server = os.environ["VERIFY_POSTMARK_TOKEN"]
        self.sender = os.environ["VERIFY_SENDER"]
        require(self.token and self.server and self.sender, "Incomplete settings")
        validate_email(self.sender)
        # Postmark 412 applies even to Sandbox servers awaiting account approval.
        self.recipient = "inspection@" + self.sender.rsplit("@", 1)[1]
        self.hub = {"Authorization": "Bearer " + self.token}
        self.post = {
            "X-Postmark-Server-Token": self.server,
            "Accept": "application/json",
        }
        info = self.get("https://api.hubapi.com/account-info/v3/details", self.hub)
        require(
            info.get("accountType") == "DEVELOPER_TEST"
            and str(info["portalId"]) == os.environ["VERIFY_HUBSPOT_ID"],
            "Wrong HubSpot account",
        )
        info = self.get("https://api.postmarkapp.com/server", self.post)
        require(
            info.get("DeliveryType") == "Sandbox"
            and str(info["ID"]) == os.environ["VERIFY_POSTMARK_ID"],
            "Wrong Postmark server",
        )

        try:
            prop = self.get(
                "https://api.hubapi.com/crm/v3/properties/contacts/mr_external_id",
                self.hub,
            )
        except (requests.RequestException, ValueError, AssertionError):
            raise PropertyCheckError(
                "Cannot read HubSpot contact property mr_external_id. Check the internal name and contact schema read access."
            ) from None
        if (
            not isinstance(prop, dict)
            or prop.get("name") != "mr_external_id"
            or prop.get("archived")
        ):
            raise PropertyCheckError(
                "Expected active HubSpot contact property mr_external_id."
            )
        if prop.get("hasUniqueValue") is not True:
            raise PropertyCheckError(
                "HubSpot contact property mr_external_id must enforce unique values (hasUniqueValue must be true)."
            )

    def reserve_write(self, account):
        identity = self.current_run, account
        require(
            self.current_run and identity not in self.writes, "Repeated sandbox write"
        )
        self.writes.add(identity)
        self.spend()

    def spend(self):
        require(self.remaining > 0, "Request budget exhausted")
        self.remaining -= 1

    def get(self, url, headers, *, evidence=None):
        if evidence is not None:
            operation = "postmark_details"
        elif "/objects/contacts/" in url:
            operation = "hubspot_contact"
        elif "/properties/contacts/" in url:
            operation = "hubspot_property"
        elif headers is self.post:
            operation = "postmark_server"
        else:
            operation = "hubspot_account"
        return self.read(operation, lambda: self._get(url, headers, evidence))

    def read(self, operation, call):
        def charged():
            self.spend()
            return call()

        return bounded_read(
            operation, charged, self.timeouts, remaining=lambda: self.remaining
        )

    def _get(self, url, headers, evidence):
        with requests.Session() as session:
            session.trust_env = False
            req = requests.Request("GET", url, headers=headers).prepare()
            response = SEND(session, req, timeout=6, allow_redirects=False)
            if evidence is not None:
                entry = {
                    "operation": "postmark_details",
                    "status": response.status_code,
                }
                evidence.append(entry)
                if response.status_code != 200:
                    try:
                        body = response.json()
                    except ValueError:
                        body = {}
                    code = body.get("ErrorCode") if isinstance(body, dict) else None
                    if type(code) is int:
                        entry["error_code"] = code
                    if response.status_code == 404 or (
                        response.status_code == 422 and code == 701
                    ):
                        return None
            require(response.status_code == 200, "Sandbox lookup failed")
            return response.json()


class Response:
    def __init__(self, status, data):
        self.status = status
        self.data = data

    def getheader(self, name, default=""):
        return "30" if name == "Retry-After" else default

    def read(self, limit):
        return self.data[:limit]


class Transport:
    def __init__(self, world, host, port=None, timeout=5):
        self.world, self.host, self.timeout = world, host, timeout
        require(port in (None, 443), "Unexpected port")

    def request(self, method, path, body, headers):
        require(method == "POST", "Unexpected method")
        self.path, self.body, self.headers = path, body, headers

    def getresponse(self):
        if self.host == "receiver.invalid":
            return self.world.webhook(self.body, self.headers)
        require(self.host == "api.hubapi.com", "Unexpected provider")
        action = self.path.rsplit("/", 1)[-1]
        require(
            action in ("read", "upsert")
            and "https://" + self.host + self.path == HubSpot.base + action,
            "Unexpected endpoint",
        )
        return self.world.hubspot(self, action)

    def close(self):
        pass


class World:
    def __init__(self, fault, sandbox=None):
        self.fault, self.sandbox = fault, sandbox
        self.recipient = sandbox.recipient if sandbox else RECIPIENT
        self.run = uuid4().hex
        if sandbox:
            sandbox.current_run = self.run
        self.effects = Counter()
        self.calls = Counter()
        self.contacts = {}
        self.receipts = {}
        self.journal = []
        self.responses = []
        self.visible = fault not in ("delayed", "lost_reply")
        self.identity = json.dumps(["north", self.run], separators=(",", ":"))

    @contextmanager
    def install(self):
        def send(session, request, **kwargs):
            return self.postmark(session, request)

        # CPython 3.12 resolves HTTPSConnection by name inside its constructor.
        # Replace only the adapter's binding so real TLS clients still work.
        client = SimpleNamespace(
            HTTPSConnection=lambda *a, **kw: Transport(self, *a, **kw),
            HTTPException=http.client.HTTPException,
        )
        with (
            patch("mailroom.adapters.http", SimpleNamespace(client=client)),
            patch.object(requests.Session, "send", send),
        ):
            yield

    def before(self, account):
        self.calls[account] += 1
        if self.calls[account] == 1:
            if self.fault == "no_write":
                raise TimeoutError
            return {"throttle": 429, "invalid": 400, "unauthorized": 401}.get(
                self.fault
            )

    def applied(self, account, reference):
        self.effects[account] += 1
        self.journal.append((account, reference))
        if (self.fault, account) in (("crash", "crm"), ("email_crash", "email")):
            raise Stopped
        if self.fault == "missing_receipt" and account == "email":
            raise TimeoutError
        if self.fault in ("lost_reply", "delayed", "immediate") or (
            self.fault == "superseded" and account == "crm"
        ):
            raise TimeoutError

    def hubspot(self, transport, action):
        item = json.loads(transport.body)["inputs"][0]
        key = item["id"]
        require(key == self.identity, "Wrong contact")
        if action == "read":
            self.calls["read"] += 1
            if self.effects["crm"] and not self.visible:
                raise TimeoutError
        else:
            require(
                item["properties"]["firstname"] == "Mailroom Verification",
                "Missing synthetic contact",
            )
            status = self.before("crm")
            if status:
                return Response(status, b"")
        if self.sandbox:

            def request():
                conn = CONNECT("api.hubapi.com", timeout=6)
                try:
                    conn.request(
                        "POST", transport.path, transport.body, transport.headers
                    )
                    resp = conn.getresponse()
                    self.responses.append(
                        {"operation": "hubspot_" + action, "status": resp.status}
                    )
                    data = resp.read(1048577)
                    if action == "upsert" and 200 <= resp.status < 300:
                        result = json.loads(data)
                        if (
                            result.get("status") == "COMPLETE"
                            and result.get("results")
                            and not result.get("errors")
                        ):
                            self.applied("crm", result["results"][0]["id"])
                    return Response(resp.status, data)
                finally:
                    conn.close()

            if action == "read":
                return self.sandbox.read("hubspot_read", request)
            self.sandbox.reserve_write("crm")
            return request()
        if action == "upsert":
            self.contacts[key] = {"mr_external_id": key, **item["properties"]}
            if self.fault == "superseded":
                self.contacts[key]["mr_revision"] = "3"
            self.applied("crm", key)
        rows = (
            [{"id": "42", "properties": self.contacts[key]}]
            if key in self.contacts
            else []
        )
        return Response(
            200, json.dumps({"status": "COMPLETE", "results": rows}).encode()
        )

    def webhook(self, body, headers):
        key = headers["Idempotency-Key"]
        stamp = headers["X-Mailroom-Timestamp"]
        signature = hmac.new(
            HOOK_SECRET.encode(), f"{stamp}.{key}.".encode() + body, hashlib.sha256
        )
        require(
            hmac.compare_digest(
                "sha256=" + signature.hexdigest(), headers["X-Mailroom-Signature"]
            )
            and abs(time.time() - int(stamp)) < 300
            and json.loads(body)["run"] == self.run,
            "Bad webhook",
        )
        status = self.before("hook")
        if status:
            return Response(status, b"")
        self.receipts[key] = self.run
        self.applied("hook", key)
        return Response(204, b"")

    def postmark(self, session, request):
        require(
            request.url == "https://api.postmarkapp.com/email"
            and request.method == "POST",
            "Unexpected API",
        )
        data = json.loads(request.body)
        require(
            data["To"] == self.recipient and not data.get("Bcc") and not data.get("Cc"),
            "Wrong recipients",
        )
        headers = {h["Name"]: h["Value"] for h in data["Headers"]}
        attempt = UUID(headers["X-Mailroom-Attempt"])
        status = self.before("email")
        if self.sandbox:
            self.sandbox.reserve_write("email")
            response = SEND(
                session, request, timeout=6, allow_redirects=False, proxies={}
            )
        else:
            response = requests.Response()
            response.status_code = status or 200
            response.request = request
            response.headers["Retry-After"] = "30"
            response._content = json.dumps(
                {
                    "ErrorCode": 1 if status else 0,
                    "Message": "Invalid" if status else "OK",
                    "MessageID": str(uuid4()),
                    "To": RECIPIENT,
                }
            ).encode()
        entry = {"operation": "postmark_send", "status": response.status_code}
        self.responses.append(entry)
        try:
            result = response.json()
        except ValueError:
            return response
        code = result.get("ErrorCode") if isinstance(result, dict) else None
        if type(code) is int:
            entry["error_code"] = code
        if response.status_code == 200 and code == 0:
            message_id = str(UUID(response.json()["MessageID"]))
            self.receipts[message_id] = attempt
            self.applied("email", message_id)
        return response

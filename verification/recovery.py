"""Bounded Postmark sandbox experiment. The worker never receives a send result."""

from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

from django.core.validators import validate_email

from mailroom.contrib.postmark import _confirm
from mailroom.models import Attempt, Delivery, Feedback
from mailroom.operations import metrics

from .interruption import SOURCE
from .providers import require
from .reads import bounded_read

API = "https://api.postmarkapp.com"


class Recovery:
    def __init__(self, env, session):
        self.stage = "configuration"
        self.report = {
            "passed": False,
            "submissions": 0,
            "polls": 0,
            "provider_reads": 0,
        }
        self.session = session
        session.trust_env = False
        self.origin = env["VERIFY_CALLBACK_URL"].rstrip("/")
        url = urlsplit(self.origin)
        key = env["VERIFY_CALLBACK_KEY"]
        token = env["VERIFY_POSTMARK_TOKEN"]
        require(
            url.scheme == "https"
            and url.hostname
            and not url.username
            and not url.password
            and not url.path
            and not url.query
            and not url.fragment
            and len(key) >= 32
            and token
            and key != token,
            "Configuration",
        )
        self.reader = {"Authorization": "Bearer " + key}
        self.provider = {"X-Postmark-Server-Token": token, "Accept": "application/json"}
        self.server_id = env["VERIFY_POSTMARK_ID"]
        self.sender = env["VERIFY_SENDER"]
        validate_email(self.sender)
        self.recipient = "inspection@" + self.sender.rsplit("@", 1)[1]

    def request(self, method, url, headers, expected=(200,), **options):
        def invoke():
            if method == "GET" and headers is self.provider:
                self.report["provider_reads"] += 1
            return self.session.request(
                method,
                url,
                headers=headers,
                allow_redirects=False,
                timeout=6,
                **options,
            )

        response = (
            bounded_read(
                self.stage, invoke, self.report.setdefault("read_timeouts", [])
            )
            if method == "GET"
            else invoke()
        )
        if response.status_code not in expected:
            self.report["http_status"] = response.status_code
            response.close()
            raise ValueError("Unexpected HTTP status")
        return response

    def read(self, path):
        with self.request("GET", API + path, self.provider) as response:
            return response.json()

    def preflight(self):
        self.stage = "sandbox_identity"
        info = self.read("/server")
        require(
            info["DeliveryType"] == "Sandbox" and str(info["ID"]) == self.server_id,
            "Sandbox identity",
        )
        self.stage = "webhook_configuration"
        hooks = self.read("/webhooks?MessageStream=outbound")["Webhooks"]
        for issue, matches in (
            ("stream", lambda h: h.get("MessageStream") == "outbound"),
            ("url", lambda h: h.get("Url") == self.origin + "/delivery"),
            (
                "delivery",
                lambda h: (
                    h.get("Triggers", {}).get("Delivery", {}).get("Enabled") is True
                ),
            ),
            ("status", lambda h: h.get("Status", "verified") == "verified"),
            (
                "username",
                lambda h: (h.get("HttpAuth") or {}).get("Username") == "postmark",
            ),
        ):
            hooks = [h for h in hooks if matches(h)]
            if not hooks:
                self.report["webhook_issue"] = issue
                raise AssertionError("Webhook configuration")

    def check_relay(self):
        self.preflight()
        self.reader["X-Attempt"] = str(uuid4())
        self.stage = "registration"
        self.inbox("PUT", (201,)).close()
        try:
            self.stage = "reservation_read"
            self.inbox("GET", (204,)).close()
        finally:
            stage = self.stage
            self.stage = "cleanup"
            self.inbox("DELETE", (204,)).close()
            self.stage = stage
        self.stage = "complete"
        self.report.update(passed=True, preflight_only=True)

    def inbox(self, method, expected):
        return self.request(method, self.origin + "/attempt", self.reader, expected)

    def submit(self, payload):
        self.stage = "submission"
        require(
            not self.report["submissions"]
            and payload["From"] == self.sender
            and payload["To"] == self.recipient
            and not payload.get("Cc")
            and not payload.get("Bcc")
            and payload.get("MessageStream", "outbound") == "outbound",
            "Invalid submission",
        )
        self.report["submissions"] += 1
        # Headers establish HTTP success. Never decode or retain the response body.
        with self.request(
            "POST", API + "/email", self.provider, json=payload, stream=True
        ):
            pass

    def receive(self):
        self.stage = "callback"
        for pause in (0, 1, 2, 4, 8, 10, 15, 20, 30):
            if pause:
                sleep(pause)
            self.report["polls"] += 1
            with self.inbox("GET", (200, 204)) as response:
                if response.status_code == 200:
                    return response.json()
        raise TimeoutError("No delivery evidence")

    def audit(self, event, payload):
        self.stage = "provider_audit"
        for delay in (0, 2, 4, 8, 16):
            if delay:
                sleep(delay)
            result = self.read(
                "/messages/outbound?count=2&offset=0&metadata_mr_attempt="
                + self.reader["X-Attempt"]
            )
            count = result["TotalCount"]
            self.report["provider_matches"] = int(count)
            if count == 0:
                continue
            require(count == 1 and len(result["Messages"]) == 1, "Duplicate effects")
            message = result["Messages"][0]
            require(
                message["MessageID"] == event["MessageID"]
                and message["Subject"] == payload["Subject"]
                and message["Metadata"] == payload["Metadata"],
                "Mismatched effect",
            )
            return
        raise TimeoutError("Missing effect")

    def run(self, lab):
        self.preflight()
        self.stage = "inspection"
        lab.addresses = {"sender": self.sender, "recipient": self.recipient}
        proc, payload = lab.begin()
        attempt = Attempt.objects.get()
        self.reader["X-Attempt"] = str(attempt.token)
        self.stage = "registration"
        self.inbox("PUT", (201,)).close()
        try:
            start = monotonic()
            self.submit(payload)
            self.stage = "restart"
            lab.interrupt(proc)
            lab.restart()
            require(
                Delivery.objects.get().state == "unknown"
                and not Feedback.objects.exists(),
                "Expected hold",
            )
            event = self.receive()
            self.report["callback_observed_ms"] = round((monotonic() - start) * 1000)
            self.stage = "correlation"
            require(
                event["RecordType"] == "Delivery"
                and event["Recipient"] == self.recipient
                and event["Metadata"] == payload["Metadata"],
                "Unexpected callback",
            )
            self.audit(event, payload)
            self.stage = "reconciliation"
            # The relay checked Basic auth. Apply the original, authenticated fields.
            for _ in range(2):
                _confirm("lab", SOURCE, event)
            attempt.refresh_from_db()
            require(
                attempt.outcome == "confirmed"
                and attempt.resolved_by == "mailroom.feedback"
                and Feedback.objects.count() == 1
                and Delivery.objects.get().state == "accepted"
                and Attempt.objects.count() == 1,
                "Recovery failed",
            )
            stats = metrics("north")
            require(
                stats["operator_decisions"] == 0
                and stats["automatic_resolutions"] == 1,
                "Unexpected intervention",
            )
            self.report.update(
                resolution_ms=stats["mean_resolution_ms"],
                elapsed_ms=round((monotonic() - start) * 1000),
                attempts=Attempt.objects.count(),
                receipts=Feedback.objects.count(),
                operator_decisions=stats["operator_decisions"],
            )
        finally:
            stage = self.stage
            self.stage = "cleanup"
            self.inbox("DELETE", (204,)).close()
            self.stage = stage
        self.stage = "complete"
        self.report["passed"] = True

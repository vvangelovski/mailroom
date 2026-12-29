"""Use the real inbox and a simulated Postmark service, with no sockets."""

import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import requests
from django.test import SimpleTestCase

from mailroom.models import Delivery, Feedback

from .maintenance import InspectionProcess
from .recovery import API, Recovery
from .relay import Inbox

ORIGIN = "https://inbox.invalid"
ENV = {
    "VERIFY_POSTMARK_ID": "123",
    "VERIFY_POSTMARK_TOKEN": "fixture",
    "VERIFY_SENDER": "sender@example.org",
    "VERIFY_CALLBACK_URL": ORIGIN,
    "VERIFY_CALLBACK_KEY": "a" * 40,
}


class Simulation:
    def __init__(self):
        self.relay = Inbox("b" * 40, ENV["VERIFY_CALLBACK_KEY"])
        self.writes = 0
        self.fault = None
        self.polls = self.searches = 0

    def invoke(self, path, method, auth, event=None, token=""):
        data = json.dumps(event).encode()
        env = {
            "PATH_INFO": path,
            "REQUEST_METHOD": method,
            "HTTP_AUTHORIZATION": auth.decode(),
            "CONTENT_LENGTH": str(len(data)),
            "wsgi.input": BytesIO(data),
            "HTTP_X_ATTEMPT": token,
        }
        response = requests.Response()

        def start(status, headers):
            response.status_code = int(status.split()[0])

        response._content = b"".join(self.relay(env, start))
        response._content_consumed = True
        return response

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def deliver(self):
        response = self.invoke("/delivery", "POST", self.relay.basic, self.event)
        if response.status_code != 200:
            raise AssertionError("Relay rejected delivery")

    def request(self, method, url, headers, **kwargs):
        assert kwargs["allow_redirects"] is False
        if url == ORIGIN + "/attempt":
            if method == "GET":
                self.polls += 1
                if self.fault == "delayed" and self.polls == 2:
                    self.deliver()
            return self.invoke(
                "/attempt",
                method,
                headers["Authorization"].encode(),
                token=headers["X-Attempt"],
            )
        assert headers["X-Postmark-Server-Token"] == "fixture"
        if url == API + "/server":
            result = {
                "ID": 123,
                "DeliveryType": "Live" if self.fault == "live" else "Sandbox",
            }
        elif url == API + "/webhooks?MessageStream=outbound":
            result = {
                "Webhooks": [
                    {
                        "Url": ORIGIN + "/delivery",
                        "MessageStream": "other"
                        if self.fault == "stream"
                        else "outbound",
                        "HttpAuth": {"Username": "postmark"},
                        "Status": "unverified"
                        if self.fault == "unverified"
                        else "verified",
                        "Triggers": {"Delivery": {"Enabled": self.fault != "disabled"}},
                    }
                ]
            }
        elif url == API + "/email":
            assert method == "POST" and kwargs["stream"]
            self.writes += 1
            payload = kwargs["json"]
            self.event = {
                "MessageID": str(uuid4()),
                "RecordType": "Delivery",
                "Recipient": payload["To"],
                "Metadata": payload["Metadata"],
            }
            self.message = {**self.event, "Subject": payload["Subject"]}
            if self.fault == "wrong":
                self.event["Recipient"] = "wrong@example.org"
            if self.fault not in ("missing", "delayed"):
                self.deliver()
                self.deliver()
            result = None
        elif (
            url
            == API
            + "/messages/outbound?count=2&offset=0&metadata_mr_attempt="
            + self.event["Metadata"]["mr_attempt"]
        ):
            result = {
                "TotalCount": 2 if self.fault == "duplicate" else 1,
                "Messages": [self.message],
            }
            self.searches += 1
            if self.fault == "delayed" and self.searches == 1:
                result = {"TotalCount": 0, "Messages": []}
        else:
            raise AssertionError("Unexpected network request")
        response = requests.Response()
        response.status_code = 200
        response._content = (
            json.dumps(result).encode() if result else b"reply deliberately lost"
        )
        response._content_consumed = True
        return response


class IsolationCases:
    def test_evidence_isolation(self):
        from mailroom.contrib.postmark import _confirm
        from mailroom.feedback import Disputed

        from .interruption import SOURCE

        service = self.service()
        proc, payload = self.begin()
        self.interrupt(proc)
        self.restart()
        token = payload["Metadata"]["mr_attempt"]
        stale = str(uuid4())
        event = {
            "RecordType": "Delivery",
            "Recipient": payload["To"],
            "Metadata": payload["Metadata"],
            "MessageID": str(uuid4()),
        }

        def control(method, key=token):
            return service.invoke("/attempt", method, service.relay.bearer, token=key)

        def post(data):
            return service.invoke(
                "/delivery", "POST", service.relay.basic, data
            ).status_code

        self.assertEqual(control("PUT").status_code, 201)
        self.addCleanup(control, "DELETE")
        self.assertEqual(
            post(dict(event, Metadata=dict(event["Metadata"], mr_attempt=stale))), 200
        )
        self.assertEqual(control("GET").status_code, 204)
        self.assertEqual(control("DELETE", stale).status_code, 404)
        self.assertEqual(post(event), 200)
        self.assertEqual(post(event), 200)
        conflict = dict(event, MessageID=str(uuid4()))
        self.assertEqual(post(conflict), 409)
        evidence = control("GET").json()
        self.assertEqual(evidence, event)
        with self.assertRaises(ValueError):
            _confirm("lab", dict(SOURCE, tenant="south"), evidence)
        with self.assertRaises(ValueError):
            _confirm(
                "lab",
                SOURCE,
                dict(evidence, Metadata=dict(event["Metadata"], mr_proof="0" * 64)),
            )
        self.assertFalse(Feedback.objects.exists())
        self.assertEqual(Delivery.objects.get().state, "unknown")
        for _ in range(2):
            _confirm("lab", SOURCE, evidence)
        with self.assertRaises(Disputed):
            _confirm("lab", SOURCE, conflict)
        self.assertEqual(Feedback.objects.count(), 1)
        self.assertEqual(Delivery.objects.get().state, "accepted")
        self.assertEqual(control("DELETE").status_code, 204)


class RecoveryLab(IsolationCases, InspectionProcess):
    def service(self):
        return Simulation()

    def assert_clean(self, service):
        token = service.event["Metadata"]["mr_attempt"]
        result = service.invoke("/attempt", "GET", service.relay.bearer, token=token)
        self.assertEqual(result.status_code, 404)

    def test_preflight_workflow(self):
        from .live_recovery import LiveRecovery

        service = self.service()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "report.json"
            env = dict(
                ENV,
                VERIFY_REPORT=str(path),
                VERIFY_MODE="sandbox-recovery",
                VERIFY_PREFLIGHT_ONLY="true",
            )
            with (
                patch.dict("os.environ", env),
                patch(
                    "verification.live_recovery.requests.Session", return_value=service
                ),
            ):
                LiveRecovery.test_postmark(self)
            report = json.loads(path.read_text())
        self.assertTrue(report["preflight_only"])
        self.assertEqual((service.writes, report["submissions"]), (0, 0))

    def test_zero_send(self):
        service = self.service()
        recovery = Recovery(ENV, service)
        recovery.check_relay()
        self.assertTrue(recovery.report["preflight_only"])
        self.assertEqual((service.writes, recovery.report["submissions"]), (0, 0))
        self.assertEqual(
            service.invoke(
                "/attempt",
                "GET",
                service.relay.bearer,
                token=recovery.reader["X-Attempt"],
            ).status_code,
            404,
        )

    def test_denied_and_busy(self):
        service = self.service()
        wrong = Recovery(dict(ENV, VERIFY_CALLBACK_KEY="c" * 40), service)
        with self.assertRaises(ValueError):
            wrong.check_relay()
        self.assertEqual(wrong.report["http_status"], 403)
        token = str(uuid4())
        self.assertEqual(
            service.invoke(
                "/attempt", "PUT", service.relay.bearer, token=token
            ).status_code,
            201,
        )
        busy = Recovery(ENV, service)
        with self.assertRaises(ValueError):
            busy.check_relay()
        self.assertEqual(busy.report["http_status"], 409)
        self.assertEqual(
            service.invoke(
                "/attempt", "DELETE", service.relay.bearer, token=token
            ).status_code,
            204,
        )
        self.assertEqual(service.writes, 0)

    def test_recovery(self):
        service = self.service()
        from .live_recovery import LiveRecovery

        with TemporaryDirectory() as folder:
            path = Path(folder) / "report.json"
            env = dict(ENV, VERIFY_REPORT=str(path), VERIFY_MODE="sandbox-recovery")
            with (
                patch.dict("os.environ", env),
                patch(
                    "verification.live_recovery.requests.Session", return_value=service
                ),
            ):
                LiveRecovery.test_postmark(self)
            report = json.loads(path.read_text())
        self.assertTrue(report["passed"])
        self.assertEqual(report["operator_decisions"], 0)
        self.assertEqual(report["provider_matches"], 1)
        self.assertEqual(service.writes, 1)
        self.assert_clean(service)
        self.assertNotIn(ENV["VERIFY_SENDER"], json.dumps(report))

    def test_delayed_callback_and_index(self):
        service = self.service()
        service.fault = "delayed"
        experiment = Recovery(ENV, service)
        with patch("verification.recovery.sleep") as wait:
            experiment.run(self)
        self.assertTrue(experiment.report["passed"])
        self.assertEqual([c.args[0] for c in wait.call_args_list], [1, 2])
        self.assertEqual((service.writes, service.polls, service.searches), (1, 2, 2))

    def held(self, fault, stage):
        service = self.service()
        service.fault = fault
        experiment = Recovery(ENV, service)
        with (
            patch("verification.recovery.sleep"),
            self.assertRaises((AssertionError, TimeoutError)),
        ):
            experiment.run(self)
        self.assertEqual(experiment.stage, stage)
        if fault == "missing":
            self.assertEqual((service.polls, service.searches), (9, 0))
        self.assertEqual(service.writes, 1)
        self.assert_clean(service)
        self.assertFalse(Feedback.objects.exists())
        self.assertEqual(Delivery.objects.get().state, "unknown")

    def test_no_callback(self):
        self.held("missing", "callback")

    def test_wrong_recipient(self):
        self.held("wrong", "correlation")

    def test_duplicate_effect(self):
        self.held("duplicate", "provider_audit")


class RelayTests(SimpleTestCase):
    def test_preflight(self):
        for fault in ("disabled", "live", "unverified"):
            service = Simulation()
            service.fault = fault
            with self.assertRaises(AssertionError):
                Recovery(ENV, service).preflight()
            self.assertEqual(service.writes, 0)

    def test_stream(self):
        service = Simulation()
        service.fault = "stream"
        experiment = Recovery(ENV, service)
        with self.assertRaises(AssertionError):
            experiment.check_relay()
        self.assertEqual(experiment.report["webhook_issue"], "stream")
        self.assertEqual(service.writes, 0)

    def test_credentials_and_expiry(self):
        s = Simulation()
        token = str(uuid4())
        self.assertEqual(s.invoke("/delivery", "POST", s.relay.bearer).status_code, 403)
        self.assertEqual(
            s.invoke("/attempt", "GET", s.relay.basic, token=token).status_code, 403
        )

        def control(method):
            return s.invoke("/attempt", method, s.relay.bearer, token=token).status_code

        self.assertEqual(control("PUT"), 201)
        self.assertEqual(control("PUT"), 409)
        event = {
            "RecordType": "Delivery",
            "Recipient": "test@example.org",
            "MessageID": str(uuid4()),
            "Metadata": {"mr_attempt": str(uuid4()), "mr_proof": "x"},
        }

        def send():
            return s.invoke("/delivery", "POST", s.relay.basic, event).status_code

        self.assertEqual(send(), 200)
        self.assertEqual(control("GET"), 204)
        event["Metadata"]["mr_attempt"] = token
        self.assertEqual(send(), 200)
        event["MessageID"] = str(uuid4())
        self.assertEqual(send(), 409)
        s.relay.deadline = 0
        self.assertEqual(control("GET"), 404)
        self.assertIsNone(s.relay.event)


class ProbeTests(SimpleTestCase):
    def test_isolation_guard_and_transport(self):
        from .isolation import Probe

        env = {
            "ISOLATION_ORIGIN": ORIGIN,
            "ISOLATION_PASSWORD": "b" * 40,
            "ISOLATION_KEY": "a" * 40,
        }
        with requests.Session() as session:
            for wrong in (
                {"VERIFY_CALLBACK_URL": ORIGIN + "/"},
                {"ISOLATION_ORIGIN": "http://example.org"},
                {"ISOLATION_KEY": "b" * 40},
            ):
                with self.assertRaises(ValueError):
                    Probe(session, {**env, **wrong})
            probe = Probe(session, env)
            with patch.object(session, "request") as request:
                probe.invoke("/attempt", "GET", probe.bearer, token="test")
                self.assertEqual(request.call_args.args, ("GET", ORIGIN + "/attempt"))
                self.assertFalse(request.call_args.kwargs["allow_redirects"])
                self.assertFalse(session.trust_env)

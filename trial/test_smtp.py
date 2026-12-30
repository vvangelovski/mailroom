import smtplib
from socketserver import StreamRequestHandler, ThreadingTCPServer
from threading import Thread
from unittest.mock import patch

from django.test import TransactionTestCase, override_settings

from mailroom.models import Attempt, Delivery
from mailroom.worker import work

from .test_preferences import plan, prefer


class Faults(StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 test\r\n")
        while line := self.rfile.readline():
            command = line.split()[0].upper()
            reply = b"250 OK"
            if command == b"QUIT":
                return
            if command == b"RCPT" and self.server.refuse:
                reply = self.server.refuse
            if command == b"DATA":
                self.wfile.write(b"354 continue\r\n")
                while True:
                    line = self.rfile.readline()
                    if not line:
                        return
                    if line == b".\r\n":
                        break
                self.server.bodies += 1
                reply = self.server.result
                if reply is None:
                    return
            self.wfile.write(reply + b"\r\n")


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
    EMAIL_HOST="127.0.0.1",
    EMAIL_TIMEOUT=3,
    MAILROOM_DESTINATIONS={
        ("north", "smtp"): {
            "adapter": "mailroom.adapters.Email",
            "options": {
                "recipient": lambda *_: "demo@example.invalid",
                "subject": "test",
                "text": "receipt",
            },
        }
    },
)
class SMTP(TransactionTestCase):
    def setUp(self):
        prefer(True)
        plan()
        renderer = patch("mailroom.adapters.render_to_string", return_value="sample")
        renderer.start()
        self.addCleanup(renderer.stop)

    def exercise(self, expected, refuse=None, result=b"250 accepted"):
        with ThreadingTCPServer(("127.0.0.1", 0), Faults) as server:
            server.refuse = refuse
            server.result = result
            server.bodies = 0
            thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            try:
                with self.settings(EMAIL_PORT=server.server_address[1]):
                    self.assertEqual(work(limit=1)[expected], 1)
                    if expected != "retry":
                        self.assertEqual(work(), {"expired": 0})
                self.assertEqual(server.bodies, 0 if refuse else 1)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(Delivery.objects.get().state, expected)
        self.assertEqual(Attempt.objects.get().outcome, expected)
        self.assertNotIn("private", Attempt.objects.get().diagnostic)

    def test_refused(self):
        self.exercise("failed", refuse=b"550 private")

    def test_temporary(self):
        self.exercise("retry", refuse=b"450 private")

    def test_data_retry(self):
        self.exercise("retry", result=b"451 private")

    def test_data_rejected(self):
        self.exercise("failed", result=b"554 private")

    def test_lost_reply(self):
        self.exercise("unknown", result=None)

    def test_accepted_then_disconnect(self):
        self.exercise("accepted")

    def test_connection_refused(self):
        with patch(
            "django.core.mail.backends.smtp.EmailBackend.open",
            side_effect=ConnectionRefusedError,
        ):
            self.assertEqual(work()["retry"], 1)

    def test_authentication(self):
        with patch(
            "django.core.mail.backends.smtp.EmailBackend.open",
            side_effect=smtplib.SMTPAuthenticationError(535, b"private"),
        ):
            self.assertEqual(work()["failed"], 1)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_custom_backend(self):
        with patch(
            "django.core.mail.backends.locmem.EmailBackend.send_messages",
            side_effect=ConnectionRefusedError,
        ):
            self.assertEqual(work()["unknown"], 1)

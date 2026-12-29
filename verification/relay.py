"""Single-process WSGI inbox for one short-lived sandbox experiment."""

import hmac
import json
import os
from base64 import b64encode
from http import HTTPStatus
from threading import Lock, Timer
from time import monotonic
from uuid import UUID


class Inbox:
    def __init__(self, password, reader, ttl=240):
        if min(len(password), len(reader)) < 32 or password == reader:
            raise ValueError("Provide independent webhook and runner secrets")
        self.basic = b"Basic " + b64encode(("postmark:" + password).encode())
        self.bearer = ("Bearer " + reader).encode()
        self.lock = Lock()
        self.ttl = ttl
        self.timer = self.attempt = self.event = None
        self.deadline = 0

    def clear(self):
        self.attempt = self.event = None
        if self.timer:
            self.timer.cancel()
            self.timer = None

    def expire(self):
        with self.lock:
            if monotonic() >= self.deadline:
                self.clear()

    def dispatch(self, env):
        path, method = env["PATH_INFO"], env["REQUEST_METHOD"]
        callback = path == "/delivery" and method == "POST"
        if not callback and (
            path != "/attempt" or method not in ("PUT", "GET", "DELETE")
        ):
            return 404, None
        auth = env.get("HTTP_AUTHORIZATION", "").encode()
        if not hmac.compare_digest(auth, self.basic if callback else self.bearer):
            return 403, None
        if callback:
            size = int(env.get("CONTENT_LENGTH") or "0")
            if not 0 < size <= 65536:
                return 413, None
            data = json.loads(env["wsgi.input"].read(size))
            if data["RecordType"] != "Delivery":
                return 400, None
            meta = data.get("Metadata") or {}
            if not meta.get("mr_attempt"):
                # Other sandbox sends and provider verification probes.
                return 200, None
            token = str(UUID(meta["mr_attempt"]))
            event = {
                "RecordType": "Delivery",
                "Recipient": data["Recipient"],
                "MessageID": str(UUID(data["MessageID"])),
                "Metadata": {"mr_attempt": token, "mr_proof": meta["mr_proof"]},
            }
        else:
            token = str(UUID(env["HTTP_X_ATTEMPT"]))
        return self.exchange(method, token, event if callback else None)

    def exchange(self, method, token, event):
        callback = method == "POST"
        with self.lock:
            if monotonic() >= self.deadline:
                self.clear()
            if method == "PUT":
                if self.attempt:
                    return 409, None
                self.attempt = token
                self.deadline = monotonic() + self.ttl
                self.timer = Timer(self.ttl, self.expire)
                self.timer.daemon = True
                self.timer.start()
                return 201, None
            if token != self.attempt:
                return (200 if callback else 404), None
            if callback:
                if self.event and self.event != event:
                    return 409, None
                self.event = event
                return 200, None
            if method == "DELETE":
                self.clear()
                return 204, None
            return (200, self.event) if self.event else (204, None)

    def __call__(self, env, start_response):
        try:
            code, data = self.dispatch(env)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            code, data = 400, None
        start_response(
            f"{code} {HTTPStatus(code).phrase}",
            [("Cache-Control", "no-store"), ("Content-Type", "application/json")],
        )
        return [json.dumps(data).encode() if data else b""]


def create_app():
    return Inbox(
        os.environ["POSTMARK_CALLBACK_PASSWORD"], os.environ["VERIFY_CALLBACK_KEY"]
    )

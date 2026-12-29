"""Explicit synthetic probe for a dedicated test relay. Never contacts Postmark."""

import os
from base64 import b64encode
from urllib.parse import urlsplit

import requests

from .maintenance import InspectionProcess
from .recovery_tests import IsolationCases


class Probe:
    def __init__(self, session, env):
        self.session = session
        session.trust_env = False
        self.origin = env["ISOLATION_ORIGIN"].rstrip("/")
        url = urlsplit(self.origin)
        password = env["ISOLATION_PASSWORD"]
        reader = env["ISOLATION_KEY"]
        if (
            url.scheme != "https"
            or not url.hostname
            or url.path
            or url.username is not None
            or url.query
            or url.fragment
            or self.origin.lower()
            == env.get("VERIFY_CALLBACK_URL", "").rstrip("/").lower()
            or min(len(password), len(reader)) < 32
            or password == reader
        ):
            raise ValueError(
                "Use an independent HTTPS test relay and distinct credentials"
            )
        self.relay = self
        self.basic = b"Basic " + b64encode(("postmark:" + password).encode())
        self.bearer = ("Bearer " + reader).encode()

    def invoke(self, path, method, auth, event=None, token=""):
        return self.session.request(
            method,
            self.origin + path,
            headers={"Authorization": auth.decode(), "X-Attempt": token},
            json=event,
            allow_redirects=False,
            timeout=6,
        )


class IsolatedRelay(IsolationCases, InspectionProcess):
    # This module is never part of normal discovery. Restrict the live label
    # to the single synthetic protocol test even when run at class scope.
    @classmethod
    def setUpClass(cls):
        if os.getenv("VERIFY_MODE") != "isolated-relay":
            raise ValueError("Explicit isolated-relay mode required")
        super().setUpClass()

    def service(self):
        return Probe(self.enterContext(requests.Session()), os.environ)

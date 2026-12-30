"""Explicit process-local simulator. Use only with disposable data."""

from django.conf import settings

from .sdk import Message, Rejected, Retryable, Uncertain


class Mailbox:
    def __init__(self, scenario="accepted"):
        if not settings.DEBUG or scenario not in (
            "accepted",
            "rejected",
            "throttled",
            "lost",
            "no_write",
        ):
            raise ValueError("Use a known scenario in DEBUG mode")
        self.scenario = scenario
        self.messages = []

    def send(self, job, identity):
        if not settings.DEBUG or self.scenario == "rejected":
            raise Rejected()
        if self.scenario == "throttled":
            raise Retryable(after=30)
        if self.scenario != "no_write":
            self.messages.append(Message.from_job(job))
        if self.scenario in ("no_write", "lost"):
            raise Uncertain()

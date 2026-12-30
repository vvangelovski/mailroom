"""Opt-in queue for single-recipient plain text or multipart Django messages."""

import json
from uuid import uuid4

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.mail.backends.base import BaseEmailBackend
from django.core.validators import validate_email
from django.db import transaction

from .capabilities import Capabilities
from .destinations import Rejected, Uncertain
from .planner import Notification, enqueue


class QueueBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        if not email_messages:
            return 0
        config = settings.MAILROOM_EMAIL
        count = 0
        try:
            with transaction.atomic():
                for message in email_messages:
                    alternatives = getattr(message, "alternatives", ())
                    if (
                        len(message.to) != 1
                        or message.cc
                        or message.bcc
                        or message.reply_to
                        or message.attachments
                        or len(alternatives) > 1
                        or (
                            alternatives
                            and (
                                alternatives[0][1] != "text/html"
                                or not isinstance(alternatives[0][0], str)
                            )
                        )
                        or message.content_subtype != "plain"
                        or message.extra_headers
                        or message.from_email != config["sender"]
                        or not isinstance(message.body, str)
                    ):
                        raise ValueError(
                            "Expected plain text, configured sender and one recipient"
                        )
                    address = message.to[0]
                    validate_email(address)
                    message.message()
                    payload = {"subject": str(message.subject), "body": message.body}
                    if alternatives:
                        payload["html"] = alternatives[0][0]
                    route = Notification(
                        "multipart-v1" if alternatives else "plain-v1",
                        config["account"],
                        "email",
                        address,
                        payload,
                        channel="email",
                        topic=config["topic"],
                        default_enabled=config.get("default_enabled", False),
                    )
                    plan = enqueue(
                        tenant=config["tenant"],
                        source="mailroom.email",
                        event_id=str(uuid4()),
                        event=payload,
                        routes=lambda route=route: [route],
                    )
                    count += int(plan.deliveries.filter(state="ready").exists())
        except Exception:
            if not self.fail_silently:
                raise
            return 0
        return count


class PlainText:
    def __init__(self, *, backend):
        if not backend:
            raise ValueError("Explicit downstream backend required")
        self.connection = get_connection(backend=backend)
        if isinstance(self.connection, QueueBackend):
            raise TypeError("Recursive mail backend")

    def send(self, job, identity):
        config = _validate_job(job)
        message = EmailMultiAlternatives(
            job.payload["subject"], job.payload["body"], config["sender"], [job.target]
        )
        if "html" in job.payload:
            message.attach_alternative(job.payload["html"], "text/html")
        if self.connection.send_messages([message]) != 1:
            raise Uncertain()


def _validate_job(job):
    config = settings.MAILROOM_EMAIL
    if (job.plan.tenant, job.account, job.plan.source, job.channel, job.topic) != (
        config["tenant"],
        config["account"],
        "mailroom.email",
        "email",
        config["topic"],
    ):
        raise Rejected()
    if job.operation != "email" or job.rule not in ("plain-v1", "multipart-v1"):
        raise Rejected()
    validate_email(job.target)
    return config


class Resend:
    capabilities = Capabilities(idempotency="time_limited", retry_owner="mailroom")

    def __init__(self, *, token, timeout=5):
        if not token or not token.isprintable() or not 0 < timeout <= 10:
            raise Rejected()
        self.token, self.timeout = token, timeout

    def send(self, job, identity):

        from .adapters import request

        config = _validate_job(job)
        data = {
            "from": config["sender"],
            "to": [job.target],
            "subject": job.payload["subject"],
            "text": job.payload["body"],
        }
        if "html" in job.payload:
            data["html"] = job.payload["html"]
        raw = request(
            "https://api.resend.com/emails",
            "POST",
            {
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
                "Idempotency-Key": identity,
                "User-Agent": "django-mailroom",
            },
            json.dumps(data, allow_nan=False).encode(),
            self.timeout,
        )
        try:
            result = json.loads(raw)
            if (
                not isinstance(result, dict)
                or not isinstance(result.get("id"), str)
                or not result["id"].strip()
            ):
                raise Uncertain()
        except ValueError:
            raise Uncertain() from None

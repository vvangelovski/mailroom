"""Opt-in queue for single-recipient plain text Django messages."""

from uuid import uuid4

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.core.mail.backends.base import BaseEmailBackend
from django.core.validators import validate_email
from django.db import transaction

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
                    if (
                        len(message.to) != 1
                        or message.cc
                        or message.bcc
                        or message.reply_to
                        or message.attachments
                        or getattr(message, "alternatives", None)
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
                    route = Notification(
                        "plain-v1",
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
        config = settings.MAILROOM_EMAIL
        if (job.plan.tenant, job.account, job.plan.source, job.channel, job.topic) != (
            config["tenant"],
            config["account"],
            "mailroom.email",
            "email",
            config["topic"],
        ):
            raise Rejected()
        message = EmailMessage(
            job.payload["subject"], job.payload["body"], config["sender"], [job.target]
        )
        if self.connection.send_messages([message]) != 1:
            raise Uncertain()

"""Classify only evidence from Django's single-recipient SMTP transport."""

import smtplib
import ssl
from contextlib import suppress

from django.conf import settings
from django.core import mail
from django.core.mail.backends.smtp import EmailBackend

from .destinations import Rejected, Retryable, Uncertain


def _refusal(code):
    if isinstance(code, int):
        if 400 <= code < 500:
            raise Retryable()
        if 500 <= code < 600:
            raise Rejected()
    raise Uncertain()


def send_email(message):
    from .email import QueueBackend

    connection = mail.get_connection()
    if isinstance(connection, QueueBackend):
        raise Rejected("Use PlainText with an independent downstream backend")
    if type(connection) is not EmailBackend:
        # Other backends may perform several operations before raising.
        try:
            count = connection.send_messages([message])
        except Exception as exc:
            if getattr(settings, "MAILROOM_CLASSIFY_ANYMAIL", False) is True:
                from .contrib.anymail import classify

                classify(exc)
            raise
        if count != 1:
            raise Uncertain()
        return
    try:
        try:
            if connection.open() is None:
                raise Retryable()
        except smtplib.SMTPResponseException as exc:
            _refusal(exc.smtp_code)
        except (ssl.SSLCertVerificationError, smtplib.SMTPNotSupportedError) as exc:
            raise Rejected() from exc
        except OSError as exc:
            # No envelope or message has been submitted yet.
            raise Retryable() from exc
        try:
            if connection.send_messages([message]) != 1:
                raise Uncertain()
        except smtplib.SMTPRecipientsRefused as exc:
            if len(exc.recipients) != 1:
                raise Uncertain() from exc
            code, _ = next(iter(exc.recipients.values()))
            _refusal(code)
        except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
            _refusal(exc.smtp_code)
        except OSError as exc:
            raise Uncertain() from exc
    finally:
        # A failed QUIT cannot change an already received DATA reply.
        with suppress(OSError):
            connection.close()

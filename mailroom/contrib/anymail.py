"""Explicitly attach to authenticated Anymail tracking signals in AppConfig.ready."""

from uuid import UUID

from anymail.signals import RejectReason, tracking

from mailroom.feedback import _record
from mailroom.preferences import validate


def connect(resolve, *, uid="mailroom.anymail", permanent=None):
    """resolve(sender,event,esp_name) must verify the source account and correlation."""

    def receive(sender, event, esp_name=None, **kwargs):
        kind = {
            "sent": "accepted",
            "delivered": "delivered",
            "complained": "complaint",
            "bounced": "soft_bounce",
            "deferred": "soft_bounce",
        }.get(event.event_type)
        if not kind or not event.event_id:
            return
        scope = resolve(sender, event, esp_name)
        if scope is None:
            return
        if event.event_type == "bounced":
            hard = (
                permanent(sender, event, esp_name) is True
                if permanent is not None
                else getattr(event, "reject_reason", None) == RejectReason.INVALID
            )
            if hard:
                kind = "hard_bounce"
        tenant, account, token = scope
        validate(tenant, account, event.event_id)
        _record(tenant, account, event.event_id, UUID(str(token)), kind)

    tracking.connect(receive, weak=False, dispatch_uid=uid)


def classify(error):
    """Single API submission only. A generic HTTP failure isn't proof of refusal."""
    from anymail.exceptions import (
        AnymailAPIError,
        AnymailInvalidAddress,
        AnymailRecipientsRefused,
        AnymailSerializationError,
        AnymailUnsupportedFeature,
    )

    from mailroom.destinations import Rejected, Retryable, Uncertain

    if isinstance(
        error,
        (
            AnymailRecipientsRefused,
            AnymailInvalidAddress,
            AnymailSerializationError,
            AnymailUnsupportedFeature,
        ),
    ):
        raise Rejected() from error
    if isinstance(error, AnymailAPIError):
        response = error.response
        code = error.status_code
        if response is not None:
            if code is not None and code != response.status_code:
                raise Uncertain() from error
            code = response.status_code
        if code in (400, 401, 403, 404, 405, 413, 415, 422):
            raise Rejected() from error
        if code == 429:
            value = (
                response.headers.get("Retry-After") if response is not None else None
            )
            if value is None:
                raise Retryable() from error
            if (
                isinstance(value, str)
                and value.isascii()
                and value.isdecimal()
                and len(value) <= 8
                and int(value) <= 31536000
            ):
                raise Retryable(after=int(value)) from error
    raise Uncertain() from error

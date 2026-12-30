"""Receive Mailroom Webhook requests using a secret unique to each tenant/source."""

import hashlib
import hmac
import json
import re
import time

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from .models import InboundReceipt, PendingEvent
from .planner import enqueue
from .preferences import validate


@transaction.atomic
def _record(*, tenant, source, identity, body, handle):
    """For already-authenticated events. Handler must only write to the default DB."""
    validate(tenant, source, identity)
    digest = hashlib.sha256(body).hexdigest()
    receipt, created = InboundReceipt.objects.get_or_create(
        tenant=tenant, source=source, identity=identity, defaults={"digest": digest}
    )
    if receipt.digest != digest:
        raise ValueError("Conflicting event body")
    if created:
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError("Expected JSON object")
        if handle is None:
            PendingEvent.objects.create(receipt=receipt, payload=data)
        else:
            handle(data)
    return receipt, created


def receive(*, tenant, source, identity, body, handle):
    """Handle an authenticated event synchronously."""
    if not callable(handle):
        raise TypeError("Expected a handler")
    return _record(
        tenant=tenant, source=source, identity=identity, body=body, handle=handle
    )[1]


def stage(*, tenant, source, identity, body):
    """Persist authenticated input for later processing. Return (receipt, created)."""
    return _record(
        tenant=tenant, source=source, identity=identity, body=body, handle=None
    )


@transaction.atomic
def process(*, tenant, source, identity, handle):
    """Commit business changes, route snapshots and completion together."""
    validate(tenant, source, identity)
    row = (
        PendingEvent.objects.select_for_update()
        .select_related("receipt")
        .get(receipt__tenant=tenant, receipt__source=source, receipt__identity=identity)
    )
    if row.completed is not None:
        return row.plan
    event_id = hashlib.sha256(
        json.dumps([source, identity], separators=(",", ":")).encode()
    ).hexdigest()
    ran = False

    def routes():
        nonlocal ran
        ran = True
        return handle(row.payload)

    plan = enqueue(
        tenant=tenant,
        source="mailroom.inbound",
        event_id=event_id,
        event={"digest": row.receipt.digest},
        routes=routes,
    )
    if not ran:
        raise ValueError("Reserved outbox identity already in use")
    row.payload = None
    row.plan = plan
    row.completed = timezone.now()
    row.save(update_fields=["payload", "plan", "completed"])
    return plan


def pending(*, tenant, source, after=0, limit=100):
    validate(tenant, source)
    if not 1 <= limit <= 1000 or after < 0:
        raise ValueError("Invalid pending page")
    return list(
        PendingEvent.objects.filter(
            receipt__tenant=tenant,
            receipt__source=source,
            completed__isnull=True,
            pk__gt=after,
        )
        .order_by("pk")
        .values_list("pk", "receipt__identity")[:limit]
    )


def _verify(request, secret):
    headers = request.headers
    stamp = headers.get("X-Mailroom-Timestamp", "")
    key = headers.get("Idempotency-Key", "")
    signature = headers.get("X-Mailroom-Signature", "")
    if (
        request.method != "POST"
        or not secret
        or not re.fullmatch("[0-9]{1,12}", stamp)
        or abs(time.time() - int(stamp)) > 300
        or not re.fullmatch("[a-f0-9]{64}", key)
        or not signature.isascii()
    ):
        raise PermissionDenied
    body = request.body
    expected = hmac.new(
        secret.encode(), f"{stamp}.{key}.".encode() + body, hashlib.sha256
    )
    if not hmac.compare_digest(signature, "sha256=" + expected.hexdigest()):
        raise PermissionDenied
    return key, body


def webhook(request, *, tenant, source, secret, handle):
    key, body = _verify(request, secret)
    return receive(tenant=tenant, source=source, identity=key, body=body, handle=handle)


def stage_webhook(request, *, tenant, source, secret):
    key, body = _verify(request, secret)
    return stage(tenant=tenant, source=source, identity=key, body=body)

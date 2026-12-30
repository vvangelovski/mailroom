"""Receive Mailroom Webhook requests using a secret unique to each tenant/source."""

import hashlib
import hmac
import json
import re
import time

from django.core.exceptions import PermissionDenied
from django.db import transaction

from .models import InboundReceipt
from .preferences import validate


@transaction.atomic
def receive(*, tenant, source, identity, body, handle):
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
        handle(data)
    return created


def webhook(request, *, tenant, source, secret, handle):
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
    return receive(tenant=tenant, source=source, identity=key, body=body, handle=handle)

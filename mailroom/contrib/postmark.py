"""Opt-in single-recipient Postmark Delivery callbacks, independent of send replies."""

import base64
import hashlib
import hmac
import json
from uuid import UUID

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import transaction
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from mailroom.feedback import Disputed, _record
from mailroom.models import Attempt
from mailroom.preferences import validate


def _source(name):
    config = getattr(settings, "MAILROOM_POSTMARK", {})[name]
    validate(name, config["tenant"], config["account"])
    auth = config["basic_auth"]
    if (
        not isinstance(auth, str)
        or not auth.partition(":")[0]
        or len(auth.partition(":")[2]) < 32
    ):
        raise ValueError("Expected username and random password")
    return config


def _proof(source, config, token, recipient):
    fields = [
        "mailroom.postmark.v1",
        source,
        config["tenant"],
        config["account"],
        str(token),
        recipient,
    ]
    return hmac.new(
        settings.SECRET_KEY.encode(),
        json.dumps(fields, separators=(",", ":")).encode(),
        hashlib.sha256,
    ).hexdigest()


def metadata(source, job, recipient):
    config = _source(source)
    if (job.plan.tenant, job.account, job.channel) != (
        config["tenant"],
        config["account"],
        "email",
    ):
        raise ValueError("Wrong Postmark scope")
    return {
        "mr_attempt": str(job.lease),
        "mr_proof": _proof(source, config, job.lease, recipient),
    }


@transaction.atomic
def _confirm(source, config, data):
    raw_token = data["Metadata"]["mr_attempt"]
    if not isinstance(raw_token, str) or not isinstance(data["MessageID"], str):
        raise TypeError("Expected UUID strings")
    token = UUID(raw_token)
    recipient = data["Recipient"]
    proof = data["Metadata"]["mr_proof"]
    message = UUID(data["MessageID"])
    if not isinstance(recipient, str) or not hmac.compare_digest(
        proof, _proof(source, config, token, recipient)
    ):
        raise ValueError("Invalid correlation")
    attempt = Attempt.objects.select_for_update(of=("self",)).get(
        token=token,
        delivery__account=config["account"],
        delivery__plan__tenant=config["tenant"],
        delivery__channel="email",
    )
    event_id = f"postmark:delivery:{message}"
    if attempt.outcome not in ("sending", "unknown", "accepted", "confirmed"):
        raise Disputed
    if (
        attempt.feedback.filter(event_id__startswith="postmark:delivery:")
        .exclude(event_id=event_id)
        .exists()
    ):
        raise Disputed
    _record(
        config["tenant"],
        config["account"],
        event_id,
        token,
        "delivered",
        allow_early=True,
    )


@csrf_exempt
@require_POST
def delivery(request, source):
    """Mount explicitly behind HTTPS. Only authenticated delivery events are evidence."""
    try:
        config = _source(source)
    except (KeyError, TypeError, ValueError):
        return HttpResponse(status=503)
    expected = b"Basic " + base64.b64encode(config["basic_auth"].encode())
    if not hmac.compare_digest(
        request.headers.get("Authorization", "").encode(), expected
    ):
        return HttpResponse(status=403)
    try:
        body = request.read(65537)
        if len(body) > 65536:
            return HttpResponse(status=413)
        data = json.loads(body.decode("utf-8"))
        if data["RecordType"] != "Delivery":
            return HttpResponse(status=400)
        _confirm(source, config, data)
    except (
        KeyError,
        TypeError,
        ValueError,
        RecursionError,
        RequestDataTooBig,
    ):
        return HttpResponse(status=400)
    except (Disputed, Attempt.DoesNotExist):
        return HttpResponse(status=409)
    return HttpResponse(status=200)

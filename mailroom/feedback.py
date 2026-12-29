"""Optional normalized provider relay. Mount explicitly on a private endpoint."""

import hashlib
import hmac
import json
import re
import time
from uuid import UUID

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import transaction
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import Attempt, Feedback
from .preferences import set_suppression, validate
from .worker import reconcile

KINDS = {"accepted", "delivered", "hard_bounce", "complaint", "soft_bounce"}


class Disputed(Exception):
    pass


@transaction.atomic
def _record(tenant, account, event_id, token, kind, *, allow_early=False):
    attempt = (
        Attempt.objects.select_for_update(of=("self",))
        .select_related("delivery__plan")
        .get(
            token=token,
            delivery__plan__tenant=tenant,
            delivery__account=account,
            delivery__channel="email",
        )
    )
    if attempt.outcome == "sending" and not allow_early:
        raise Disputed
    item, created = Feedback.objects.get_or_create(
        tenant=tenant,
        account=account,
        event_id=event_id,
        defaults={"attempt": attempt, "kind": kind},
    )
    if not created:
        if (item.attempt_id, item.kind) != (attempt.pk, kind):
            raise Disputed
        return
    if kind in ("hard_bounce", "complaint"):
        set_suppression(
            tenant=tenant,
            target=attempt.delivery.target,
            channel="email",
            reason=kind,
            blocked=True,
            actor="mailroom.feedback",
            reference=f"feedback:{item.pk}",
        )
    if kind in ("accepted", "delivered") and attempt.outcome == "unknown":
        reconcile(
            tenant=tenant,
            token=token,
            accepted=True,
            reference=f"feedback:{item.pk}",
            actor="mailroom.feedback",
        )


@csrf_exempt
@require_POST
def receive(request, source):
    config = getattr(settings, "MAILROOM_FEEDBACK", {}).get(source)
    if not config:
        return HttpResponse(status=404)
    secret = config["secret"]
    if not isinstance(secret, bytes) or len(secret) < 32:
        return HttpResponse(status=503)
    timestamp = request.headers.get("X-Mailroom-Timestamp", "")
    signature = request.headers.get("X-Mailroom-Signature", "")
    if (
        not re.fullmatch("[0-9]{1,12}", timestamp)
        or abs(time.time() - int(timestamp)) > 300
        or not re.fullmatch("sha256=[0-9a-f]{64}", signature)
    ):
        return HttpResponse(status=403)
    try:
        if int(request.META.get("CONTENT_LENGTH") or 0) > 4096:
            return HttpResponse(status=413)
        body = request.read(4097)
    except (RequestDataTooBig, ValueError):
        return HttpResponse(status=413)
    if len(body) > 4096:
        return HttpResponse(status=413)
    prefix = f"{timestamp}.{source}.".encode()
    expected = hmac.new(secret, prefix + body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest("sha256=" + expected, signature):
        return HttpResponse(status=403)
    try:
        data = json.loads(body.decode("utf8"))
        if not isinstance(data, dict) or set(data) != {"event_id", "attempt", "kind"}:
            raise ValueError
        validate(data["event_id"], data["kind"], data["attempt"])
        if data["kind"] not in KINDS or not re.fullmatch(
            "[A-Za-z0-9_.:-]+", data["event_id"]
        ):
            raise ValueError
        token = UUID(data["attempt"])
    except (ValueError, RecursionError):
        return HttpResponse(status=400)
    try:
        _record(
            config["tenant"], config["account"], data["event_id"], token, data["kind"]
        )
    except Attempt.DoesNotExist:
        return HttpResponse(status=404)
    except Disputed:
        return HttpResponse(status=409)
    return HttpResponse(status=204)

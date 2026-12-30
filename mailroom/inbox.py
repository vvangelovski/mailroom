"""Private Django inbox. The host application owns the account-to-tenant mapping."""

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import F
from django.db.models.functions import Coalesce
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.module_loading import import_string
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST

from .destinations import Rejected
from .models import Delivery, InboxEntry
from .preferences import validate


class Inbox:
    @transaction.atomic
    def send(self, job, key):
        if job.channel != "inbox" or not job.topic or job.operation != "notify":
            raise Rejected()
        title = job.payload.get("title")
        body = job.payload.get("body")
        if (
            any(
                not isinstance(text, str) or not text.strip() or "\0" in text
                for text in (title, body)
            )
            or len(title) > 200
            or len(body) > 16000
        ):
            raise Rejected()
        # A lease reclaimed by another worker cannot publish stale content.
        Delivery.objects.select_for_update().get(
            pk=job.pk, state="sending", lease=job.lease
        )
        InboxEntry.objects.get_or_create(
            delivery=job,
            defaults={
                "tenant": job.plan.tenant,
                "target": job.target,
                "title": title,
                "body": body,
            },
        )


def entries(request):
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated or not user.is_active:
        raise PermissionDenied
    resolve = getattr(settings, "MAILROOM_INBOX_SCOPE", None)
    if isinstance(resolve, str):
        resolve = import_string(resolve)
    scope = resolve(request) if callable(resolve) else None
    if not isinstance(scope, tuple) or len(scope) != 2:
        raise PermissionDenied
    try:
        validate(*scope)
    except ValueError as exc:
        raise PermissionDenied from exc
    return InboxEntry.objects.filter(tenant=scope[0], target=scope[1])


def unread(rows):
    return rows.filter(read_at=None, archived_at=None).count()


@never_cache
@require_GET
def index(request):
    rows = entries(request)
    folder = request.GET.get("folder", "all")
    if folder not in ("all", "unread", "archive"):
        raise Http404
    visible = rows.filter(archived_at__isnull=folder != "archive")
    if folder == "unread":
        visible = visible.filter(read_at=None)
    page = Paginator(visible.order_by("-pk"), 20).get_page(request.GET.get("page"))
    template = (
        "mailroom/inbox_list.html"
        if request.GET.get("fragment") == "1"
        else "mailroom/inbox.html"
    )
    return render(
        request, template, {"page": page, "unread": unread(rows), "folder": folder}
    )


@never_cache
@require_POST
@csrf_protect
def update(request, pk, action):
    now = timezone.now()
    changes = {
        "read": {"read_at": Coalesce(F("read_at"), now)},
        "unread": {"read_at": None},
        "archive": {"archived_at": Coalesce(F("archived_at"), now)},
        "restore": {"archived_at": None},
    }
    if action not in changes or not entries(request).filter(pk=pk).update(
        **changes[action]
    ):
        raise Http404
    return redirect("mailroom:index")

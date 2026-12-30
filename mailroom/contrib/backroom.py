"""Opt-in views for an AdminSite mounted through backroom.site_urls."""

from django import forms
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404, HttpResponseNotAllowed, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.views.decorators.csrf import csrf_protect

from mailroom.destinations import key
from mailroom.models import Attempt, Delivery
from mailroom.operations import decisions, metrics
from mailroom.worker import reconcile


class Evidence(forms.Form):
    outcome = forms.ChoiceField(
        choices=[
            ("", "Select a verified outcome"),
            ("yes", "Accepted by destination"),
            ("no", "Rejected by destination"),
        ]
    )
    evidence = forms.CharField(
        max_length=128,
        label="Evidence reference",
        help_text="Use a ticket or receipt ID. Keep secrets out.",
    )
    justification = forms.CharField(
        max_length=128,
        label="Why does this evidence establish the outcome?",
        help_text="Do not include personal data or credentials.",
    )
    verified = forms.BooleanField(
        label="I checked the destination and the previous worker has stopped."
    )


class Decision(Evidence):
    token = forms.UUIDField(widget=forms.HiddenInput)


class MailroomMixin:
    def mailroom_tenant(self, request):
        """Override with a server-authorized active tenant for this staff user."""
        return

    def mailroom_can_reconcile(self, request, tenant):
        return False

    def get_urls(self):
        return [
            path(
                "mailroom/operations/",
                self.admin_view(self.mailroom_overview),
                name="mailroom_operations",
            ),
            path(
                "mailroom/operations/<int:pk>/",
                self.admin_view(csrf_protect(self.mailroom_detail)),
                name="mailroom_detail",
            ),
            path(
                "mailroom/operations/batch/",
                self.admin_view(csrf_protect(self.mailroom_batch)),
                name="mailroom_batch",
            ),
            *super().get_urls(),
        ]

    def _mailroom_scope(self, request):
        tenant = self.mailroom_tenant(request)
        if (
            not isinstance(tenant, str)
            or not tenant
            or not request.user.has_perm("mailroom.view_delivery")
        ):
            raise PermissionDenied
        return tenant, Delivery.objects.filter(plan__tenant=tenant)

    def mailroom_overview(self, request):
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        tenant, jobs = self._mailroom_scope(request)
        states = (
            "failed",
            "unknown",
            "ready",
            "retry",
            "sending",
            "accepted",
            "suppressed",
            "cancelled",
            "expired",
        )
        state = request.GET.get("state", "")
        if state and state not in states:
            raise Http404
        account = request.GET.get("account", "")
        report = metrics(tenant)
        if account:
            jobs = jobs.filter(account=account)
        if state:
            jobs = jobs.filter(state=state)
        jobs = jobs.select_related("plan").order_by("-pk")
        bulk = bool(
            state == "unknown"
            and account
            and self.mailroom_can_reconcile(request, tenant)
            and request.user.has_perm("mailroom.change_delivery")
        )
        if bulk:
            jobs = jobs.prefetch_related("attempt_set")
        return TemplateResponse(
            request,
            "mailroom/operations.html",
            {
                "title": "Delivery operations",
                "tenant": tenant,
                "totals": report["accounts"],
                "report": report,
                "batch_form": Evidence() if bulk else None,
                "page": Paginator(jobs, 30).get_page(request.GET.get("page")),
                "states": states,
                "state": state,
                "account": account,
            },
        )

    def mailroom_detail(self, request, pk):
        if request.method not in ("GET", "POST"):
            return HttpResponseNotAllowed(["GET", "POST"])
        tenant, jobs = self._mailroom_scope(request)
        job = get_object_or_404(jobs.select_related("plan"), pk=pk)
        allowed = self.mailroom_can_reconcile(
            request, tenant
        ) and request.user.has_perm("mailroom.change_delivery")
        pending = (
            job.attempt_set.filter(outcome="unknown", resolution="").first()
            if job.state == "unknown"
            else None
        )
        form = None
        status = 200
        if request.method == "POST":
            if not allowed:
                raise PermissionDenied
            form = Decision(request.POST)
            if form.is_valid():
                values = form.cleaned_data
                if pending is None or pending.token != values["token"]:
                    raise Http404
                try:
                    reconcile(
                        tenant=tenant,
                        token=pending.token,
                        accepted=values["outcome"] == "yes",
                        reference=values["evidence"],
                        actor=str(request.user.pk),
                        justification=values["justification"],
                    )
                except (Attempt.DoesNotExist, Delivery.DoesNotExist) as error:
                    raise Http404 from error
                return HttpResponseRedirect(
                    reverse(f"{self.name}:mailroom_detail", args=[pk])
                )
            status = 422
        elif allowed and pending:
            form = Decision(initial={"token": pending.token})
        return TemplateResponse(
            request,
            "mailroom/detail.html",
            {
                "title": f"Delivery {pk}",
                "tenant": tenant,
                "job": job,
                "timeline": job.attempt_set.select_related("restore_batch")
                .prefetch_related("feedback")
                .order_by("started", "pk"),
                "form": form,
            },
            status=status,
        )

    def mailroom_batch(self, request):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        tenant, jobs = self._mailroom_scope(request)
        if not (
            self.mailroom_can_reconcile(request, tenant)
            and request.user.has_perm("mailroom.change_delivery")
        ):
            raise PermissionDenied
        actor = str(request.user.pk)
        salt = f"mailroom.batch.v2.{self.name}"
        signed = request.POST.get("preview")
        try:
            if signed:
                data = signing.loads(signed, salt=salt, max_age=600)
                if (tenant, actor) != (data["tenant"], data["actor"]):
                    raise PermissionDenied
                with transaction.atomic():
                    decisions(
                        tenant,
                        data["items"],
                        actor=actor,
                        justification=data["reason"],
                        apply=True,
                    )
                    # Reconcile locks the rows until the outer commit. Roll the
                    # entire batch back if the previewed destination changed.
                    current = (
                        jobs.filter(
                            attempt__token__in=[item["token"] for item in data["items"]]
                        )
                        .select_related("plan")
                        .order_by("pk")
                    )
                    if [[row.pk, key(row)] for row in current] != data["identities"]:
                        raise ValueError("Stale preview")
                return HttpResponseRedirect(reverse(f"{self.name}:mailroom_operations"))
            form = Evidence(request.POST)
            tokens = request.POST.getlist("attempt")
            if not form.is_valid() or not 1 <= len(tokens) <= 30:
                raise ValueError
            values = form.cleaned_data
            items = [
                {
                    "token": token,
                    "accepted": values["outcome"] == "yes",
                    "reference": values["evidence"],
                }
                for token in tokens
            ]
            decisions(tenant, items, actor=actor, justification=values["justification"])
            rows = list(
                jobs.filter(
                    state="unknown",
                    attempt__token__in=tokens,
                    attempt__outcome="unknown",
                )
                .select_related("plan")
                .order_by("pk")
            )
            if len(rows) != len(tokens) or len({row.account for row in rows}) != 1:
                raise ValueError
            data = {
                "tenant": tenant,
                "actor": actor,
                "items": items,
                "identities": [[row.pk, key(row)] for row in rows],
                "reason": values["justification"],
            }
            signed = signing.dumps(data, salt=salt, compress=True)
        except (
            ValueError,
            signing.BadSignature,
            Attempt.DoesNotExist,
            Delivery.DoesNotExist,
        ):
            return TemplateResponse(
                request,
                "mailroom/batch.html",
                {"title": "Review unavailable", "invalid": True},
                status=409,
            )
        return TemplateResponse(
            request,
            "mailroom/batch.html",
            {
                "title": "Review decisions",
                "tenant": tenant,
                "rows": rows,
                "values": values,
                "preview": signed,
            },
        )

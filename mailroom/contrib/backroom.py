"""Opt-in views for an AdminSite mounted through backroom.site_urls."""

from django import forms
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404, HttpResponseNotAllowed, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_protect

from mailroom.models import Attempt, Delivery, Window
from mailroom.worker import reconcile


class Decision(forms.Form):
    token = forms.UUIDField(widget=forms.HiddenInput)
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
    verified = forms.BooleanField(
        label="I checked the destination and the previous worker has stopped."
    )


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
        now = timezone.now()
        windows = {row.account: row for row in Window.objects.filter(tenant=tenant)}
        totals = list(
            jobs.values("account")
            .annotate(
                total=Count("pk"),
                failed=Count("pk", filter=Q(state="failed")),
                unknown=Count("pk", filter=Q(state="unknown")),
                retry=Count("pk", filter=Q(state="retry")),
                expired=Count("pk", filter=Q(state="expired")),
                cancelled=Count("pk", filter=Q(state="cancelled")),
                suppressed=Count("pk", filter=Q(state="suppressed")),
                accepted=Count("pk", filter=Q(state="accepted")),
            )
            .order_by("account")
        )
        for item in totals:
            window = windows.get(item["account"])
            item["condition"] = "Available"
            if window and window.owner:
                item["condition"] = "In use"
            elif window and window.available > now:
                item["condition"] = "Cooling down"
            elif item["failed"] or item["unknown"]:
                item["condition"] = "Review"
        if account:
            jobs = jobs.filter(account=account)
        if state:
            jobs = jobs.filter(state=state)
        jobs = jobs.select_related("plan").order_by("-pk")
        return TemplateResponse(
            request,
            "mailroom/operations.html",
            {
                "title": "Delivery operations",
                "tenant": tenant,
                "totals": totals,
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
                "timeline": job.attempt_set.order_by("started", "pk"),
                "form": form,
            },
            status=status,
        )

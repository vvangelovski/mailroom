"""Standalone operations views. Deliberately no automatic URL registration."""

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_deny
from django.views.decorators.csrf import csrf_protect

from .contrib.backroom import MailroomMixin


class _Empty:
    def get_urls(self):
        return []


class Dashboard(MailroomMixin, _Empty):
    def __init__(self, *, tenant, can_reconcile=None, name="mailroom_ops"):
        self.name = name
        self.mailroom_tenant = tenant
        if can_reconcile is not None:
            self.mailroom_can_reconcile = can_reconcile

    @property
    def urls(self):
        return self.get_urls(), self.name, self.name

    def admin_view(self, view):
        @never_cache
        @xframe_options_deny
        @login_required
        @csrf_protect
        @wraps(view)
        def guarded(request, *args, **kwargs):
            user = getattr(request, "user", None)
            if (
                not user
                or not user.is_authenticated
                or not user.is_active
                or not user.is_staff
            ):
                raise PermissionDenied
            response = view(request, *args, **kwargs)
            if hasattr(response, "context_data"):
                response.context_data.update(
                    mr_base="mailroom/base.html", mr_namespace=self.name
                )
            return response

        return guarded

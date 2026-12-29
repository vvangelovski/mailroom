from backroom import site_urls
from django.contrib import admin
from django.urls import path

from mailroom.contrib.backroom import MailroomMixin


class Site(MailroomMixin, admin.AdminSite):
    def mailroom_tenant(self, request):
        return "north" if request.user.username in {"operator", "viewer"} else None

    def mailroom_can_reconcile(self, request, tenant):
        return request.user.username == "operator"


urlpatterns = [path("ops/", site_urls(Site(name="ops")))]

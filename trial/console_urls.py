from django.urls import path

from mailroom.dashboard import Dashboard

site = Dashboard(
    name="ops",
    tenant=lambda request: (
        "north" if request.user.username in {"operator", "viewer"} else None
    ),
    can_reconcile=lambda request, tenant: request.user.username == "operator",
)
urlpatterns = [path("ops/", site.urls)]

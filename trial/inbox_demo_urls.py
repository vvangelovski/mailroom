from django.contrib.auth.views import LoginView
from django.urls import path

from .inbox_urls import urlpatterns as inbox

urlpatterns = [
    path("login/", LoginView.as_view(template_name="mailroom/demo_login.html")),
    *inbox,
]

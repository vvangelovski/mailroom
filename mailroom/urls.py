from django.urls import path

from . import inbox

app_name = "mailroom"
urlpatterns = [
    path("", inbox.index, name="index"),
    path("<int:pk>/<str:action>/", inbox.update, name="update"),
]

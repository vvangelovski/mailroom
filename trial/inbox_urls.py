from django.urls import include, path


def resolve_member(request):
    if request.user.username in ("ada", "ben"):
        return ("north", request.user.username)


urlpatterns = [path("inbox/", include("mailroom.urls"))]

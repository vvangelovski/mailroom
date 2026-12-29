from .settings import DATABASES, DEFAULT_AUTO_FIELD, SECRET_KEY  # noqa: F401

INSTALLED_APPS = [
    "mailroom",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
]
STATIC_URL = "/static/"
ROOT_URLCONF = "trial.inbox_urls"
MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": ["django.template.context_processors.request"]
        },
    }
]
MAILROOM_DESTINATIONS = {
    (tenant, "inbox"): {"adapter": "mailroom.inbox.Inbox"}
    for tenant in ("north", "south")
}
MAILROOM_INBOX_SCOPE = "trial.inbox_urls.resolve_member"

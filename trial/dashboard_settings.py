import secrets

from .settings import DATABASES, DEFAULT_AUTO_FIELD  # noqa: F401

SECRET_KEY = secrets.token_hex(32)
DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
ROOT_URLCONF = "trial.dashboard_urls"
STATIC_URL = "/static/"
INSTALLED_APPS = [
    "mailroom",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "backroom",
]
MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]

BACKROOM = {
    "ACCENT": "#2056a8",
    "SIDEBAR": [
        {
            "title": "Mailroom",
            "items": [{"label": "Deliveries", "url": "/ops/mailroom/operations/"}],
        }
    ],
}

from .dashboard_settings import (  # noqa: F401 - Django settings exports
    ALLOWED_HOSTS,
    DATABASES,
    DEFAULT_AUTO_FIELD,
    MIDDLEWARE,
    SECRET_KEY,
    STATIC_URL,
    TEMPLATES,
)
from .dashboard_settings import (
    INSTALLED_APPS as BASE_APPS,
)

INSTALLED_APPS = [
    name for name in BASE_APPS if name not in ("backroom", "django.contrib.admin")
]
ROOT_URLCONF = "trial.console_urls"

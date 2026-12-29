SECRET_KEY = "isolated-verification"
INSTALLED_APPS = ["mailroom"]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

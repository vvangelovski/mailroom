import os

SECRET_KEY = "disposable-test-project"
INSTALLED_APPS = ["ledgerroom.django", "trial", "mailroom"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
if os.getenv("MAILROOM_POSTGRES") == "1":
    DATABASES["default"] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "postgres",
    }

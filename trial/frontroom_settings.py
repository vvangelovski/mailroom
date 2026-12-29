from .dashboard_settings import *  # noqa: F403
from .dashboard_settings import INSTALLED_APPS
from .inbox_settings import MAILROOM_INBOX_SCOPE, MAILROOM_DESTINATIONS  # noqa: F401

INSTALLED_APPS = [
    *INSTALLED_APPS,
    "frontroom",
    "wagtail.users",
    "wagtail.snippets",
    "wagtail.documents",
    "wagtail.images",
    "wagtail.search",
    "wagtail.admin",
    "wagtail",
    "modelcluster",
    "taggit",
]
WAGTAIL_SITE_NAME = "Mailroom"
WAGTAILADMIN_BASE_URL = "http://localhost"
WAGTAIL_ENABLE_UPDATE_CHECK = False
ROOT_URLCONF = "trial.frontroom_urls"

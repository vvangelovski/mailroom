"""Use a file-backed disposable SQLite test database for the second process."""

import os

from settings import *

if not os.getenv("LAB_POSTGRES"):
    DATABASES["default"]["TEST"] = {"NAME": os.environ["MAILROOM_LAB_DB"]}

if os.getenv("MAILROOM_COMPARE") == "1":
    INSTALLED_APPS = [*INSTALLED_APPS, "verification.procurement"]
    if os.getenv("PROCUREMENT"):
        INSTALLED_APPS.append("flowroom")
        MIGRATION_MODULES = {**MIGRATION_MODULES, "flowroom": None}

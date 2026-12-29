"""Use a file-backed disposable SQLite test database for the second process."""

import os

from settings import *

if not os.getenv("LAB_POSTGRES"):
    DATABASES["default"]["TEST"] = {"NAME": os.environ["MAILROOM_LAB_DB"]}

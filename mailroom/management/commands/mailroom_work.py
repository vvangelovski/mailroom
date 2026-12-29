import json
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils.module_loading import import_string
from mailroom.worker import work


class Command(BaseCommand):
    help = "Run one bounded batch of Mailroom deliveries."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, limit, **options):
        send = getattr(settings, "MAILROOM_SEND", None)
        if isinstance(send, str):
            send = import_string(send)
        if not callable(send) or limit < 1:
            raise CommandError("Configure MAILROOM_SEND and a positive limit")
        return json.dumps(work(send, limit))

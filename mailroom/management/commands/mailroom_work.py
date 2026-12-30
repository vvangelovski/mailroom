import json
import signal
from threading import Event, current_thread, main_thread

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from django.utils.module_loading import import_string

from mailroom.destinations import dispatch
from mailroom.worker import work


class Command(BaseCommand):
    help = "Run one bounded batch of Mailroom deliveries."

    def add_arguments(self, parser):
        parser.add_argument(
            "--fair",
            action="store_true",
            help="Rotate eligible tenants within each batch.",
        )
        parser.add_argument("--loop", action="store_true")
        parser.add_argument("--idle-seconds", type=int)
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, limit, **options):
        send = getattr(settings, "MAILROOM_SEND", None)
        if send is None and (
            getattr(settings, "MAILROOM_DESTINATION_RESOLVER", None)
            or getattr(settings, "MAILROOM_DESTINATIONS", None)
        ):
            send = dispatch
        if isinstance(send, str):
            send = import_string(send)
        if not callable(send) or limit < 1:
            raise CommandError(
                "Configure MAILROOM_DESTINATIONS or MAILROOM_SEND and a positive limit"
            )
        idle = options["idle_seconds"]
        if idle is not None and (idle < 1 or not options["loop"]):
            raise CommandError("Use positive --idle-seconds with --loop")
        if not options["loop"]:
            return json.dumps(work(send, limit, fair=options["fair"]))
        stop = Event()
        main = current_thread() == main_thread()
        if main:
            previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())
        try:
            while not stop.is_set():
                close_old_connections()
                report = work(send, limit, stopped=stop.is_set, fair=options["fair"])
                if not report.get("paused") and any(report.values()):
                    self.stdout.write(json.dumps(report))
                else:
                    stop.wait(idle or 5)
        finally:
            if main:
                signal.signal(signal.SIGTERM, previous)

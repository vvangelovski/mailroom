import json

from django.core.exceptions import ObjectDoesNotExist
from django.core.management.base import BaseCommand, CommandError

from mailroom.operations import decisions, metrics, observe, redact


class Command(BaseCommand):
    help = "Inspect queue health, observe held effects, reconcile evidence or redact terminal payloads."

    def add_arguments(self, p):
        p.add_argument("action", choices=["stats", "observe", "resolve", "redact"])
        p.add_argument("--tenant", required=True)
        p.add_argument("--apply", action="store_true")
        p.add_argument("--actor")
        p.add_argument("--justification")
        p.add_argument("--file")
        p.add_argument("--days", type=int)
        p.add_argument("--age", type=int, default=None)
        p.add_argument("--alert", action="store_true")
        p.add_argument("--limit", type=int, default=100)
        p.add_argument("--max-wait", type=int, default=0)
        p.add_argument("--after", type=int, default=0)

    def handle(self, action, tenant, apply, **opts):
        try:
            if action == "stats":
                report = metrics(tenant, opts["age"])
                self.stdout.write(json.dumps(report))
                if opts["alert"] and report["alerting_accounts"]:
                    raise CommandError("Delivery incident threshold reached")
                return
            if action == "observe":
                for row in observe(
                    tenant,
                    limit=opts["limit"],
                    after=opts["after"],
                    max_wait=opts["max_wait"],
                    apply=apply,
                ):
                    self.stdout.write(json.dumps(dict(row, apply=apply)))
                return
            if action == "resolve":
                if apply and not opts["justification"]:
                    raise CommandError(
                        "Supply --justification to record a manual decision"
                    )
                if not opts["file"] or not opts["actor"]:
                    raise CommandError("Supply --file and --actor")
                with open(opts["file"], "rb") as stream:
                    data = stream.read(1048577)
                if len(data) > 1048576:
                    raise CommandError("Evidence exceeds 1 MiB")
                count = decisions(
                    tenant,
                    json.loads(data),
                    actor=opts["actor"],
                    apply=apply,
                    justification=opts["justification"],
                )
            else:
                if not opts["days"]:
                    raise CommandError("Supply --days")
                count = redact(tenant, days=opts["days"], apply=apply)
            return json.dumps({"count": count, "apply": apply})
        except (ValueError, ObjectDoesNotExist, OSError, RecursionError):
            raise CommandError(
                "Invalid options, inaccessible evidence or stale decision"
            ) from None

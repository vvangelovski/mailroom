import json
from collections import Counter

from django.core.management.base import BaseCommand

from mailroom.controls import maintain


class Command(BaseCommand):
    help = "Probe pending evidence and count eligible payloads. Pass --apply to confirm and redact."

    def add_arguments(self, parser):
        parser.add_argument("tenant")
        parser.add_argument("--retention-days", required=True, type=int)
        parser.add_argument("--after", type=int, default=0)
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--apply", action="store_true")

    def handle(self, tenant, retention_days, after, limit, apply, **kwargs):
        result = maintain(
            tenant, retention_days=retention_days, after=after, limit=limit, apply=apply
        )
        rows = result["evidence"]
        return json.dumps(
            {
                "apply": apply,
                "payloads": result["payloads"],
                "evidence": Counter(row["status"] for row in rows),
                "next_after": rows[-1]["id"] if len(rows) == limit else None,
            }
        )

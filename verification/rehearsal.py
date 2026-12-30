"""Scripted recovery drill with an independent, incomplete receiver journal."""

from time import perf_counter

from django.test import TransactionTestCase

from mailroom.api import Uncertain, decisions, metrics, work
from mailroom.models import Attempt, Delivery, Plan

from .pilot import assess
from .throughput import report


class Rehearsal(TransactionTestCase):
    def test_review(self):
        plan = Plan.objects.create(tenant="pilot", source="lab", event_id="1")
        manifest = [str(i) for i in range(1000)]
        Delivery.objects.bulk_create(
            [
                Delivery(
                    plan=plan,
                    account="dispatch",
                    operation="notify",
                    rule="v1",
                    target=k,
                    payload={},
                )
                for k in manifest
            ]
        )
        journal = {}

        def send(job):
            k = job.target
            if k != "1" or job.attempts > 1:
                journal[k] = journal.get(k, 0) + 1
            if job.attempts == 1 and int(k) < 3:
                raise Uncertain()

        self.assertEqual(work(send, limit=1000)["unknown"], 3)
        start = perf_counter()
        items = [
            {
                "token": str(a.token),
                "accepted": a.delivery.target in journal,
                "reference": "journal-" + a.delivery.target,
            }
            for a in Attempt.objects.filter(outcome="unknown").select_related(
                "delivery"
            )
            if a.delivery.target != "2"
        ]
        self.assertEqual(decisions("pilot", items, actor="reviewer"), 2)
        self.assertEqual(metrics("pilot")["states"]["unknown"], 3)
        decisions(
            "pilot",
            items,
            actor="reviewer",
            apply=True,
            justification="Complete partition for 0 and 1",
        )
        elapsed = perf_counter() - start
        self.assertEqual(work(send)["accepted"], 1)
        self.assertEqual(len(journal), 1000)
        self.assertEqual(max(journal.values()), 1)
        summary = metrics("pilot")
        self.assertEqual(summary["operator_decisions"], 2)
        records = [
            {
                "id": k,
                "effects": journal.get(k) if k != "2" else None,
                "state": state,
                "scope_verified": True,
                "review_seconds": 0,
                "decisions": int(k in ("0", "1")),
                "hold_seconds": summary["oldest_seconds"] or 0
                if state == "unknown"
                else 0,
            }
            for k, state in Delivery.objects.values_list("target", "state")
        ]
        result = assess(
            manifest, records, budget_seconds=60, max_age_seconds=3600, simulation=True
        )
        self.assertEqual(result["holds"], 1)
        self.assertEqual(result["unverified"], 1)
        self.assertFalse(result["ready_for_review"])
        report("rehearsal", {**result, "scripted_review_ms": round(elapsed * 1000, 2)})

from datetime import timedelta

from django.test import TransactionTestCase
from django.utils import timezone

from mailroom.api import Route, enqueue, work
from mailroom.models import Attempt, Window
from verification.pilot import assess


class Wakeup(TransactionTestCase):
    def setUp(self):
        self.plan = enqueue(
            tenant="t",
            source="src",
            event_id="one",
            event={},
            routes=lambda: [
                Route("v1", "dispatch", "test", str(i), {}) for i in range(2)
            ],
        )
        self.job = self.plan.deliveries.last()
        self.sent = []
        self.options = {"tenant": "t", "delivery_id": self.job.pk}

    def test_scope_and_duplicate(self):
        def send(job):
            self.sent.append(job.pk)

        work(send, tenant="other", delivery_id=self.job.pk)
        self.assertEqual(self.sent, [])
        work(send, **self.options)
        work(send, **self.options)
        self.assertEqual(self.sent, [self.job.pk])
        self.assertEqual(Attempt.objects.count(), 1)
        with self.assertRaises(ValueError):
            work(send, delivery_id=self.job.pk)
        with self.assertRaises(ValueError):
            work(send, fair=True, **self.options)

    def test_policy_and_expiry(self):
        window = Window.objects.create(
            tenant="t",
            account="dispatch",
            available=timezone.now() + timedelta(hours=1),
        )
        self.assertEqual(work(**self.options), {"expired": 0})
        self.assertFalse(Attempt.objects.exists())
        window.delete()
        self.job.expires_at = timezone.now()
        self.job.save()
        self.assertEqual(work(**self.options)["deadline_expired"], 1)

    def test_post_commit(self):
        from django.db import transaction

        with transaction.atomic():
            with self.assertRaises(RuntimeError):
                work(**self.options)
            transaction.on_commit(lambda: work(self.sent.append, **self.options))
            self.assertEqual(self.sent, [])
        self.assertEqual(self.sent, [self.job])


class Pilot(TransactionTestCase):
    def test_gates(self):
        manifest = [str(i) for i in range(1000)]
        rows = [
            {
                "id": k,
                "effects": 1,
                "state": "accepted",
                "scope_verified": True,
                "review_seconds": 0,
                "hold_seconds": 0,
                "decisions": 0,
            }
            for k in manifest
        ]

        def evaluate(simulation=False):
            return assess(
                manifest,
                rows,
                budget_seconds=5,
                max_age_seconds=10,
                simulation=simulation,
            )

        self.assertTrue(evaluate()["ready_for_review"])
        self.assertFalse(evaluate(True)["ready_for_review"])
        rows[0].update(effects=0)
        rows[1].update(effects=2, scope_verified=False)
        rows[2].update(state="unknown", effects=None, hold_seconds=11, review_seconds=6)
        self.assertCountEqual(
            evaluate()["blockers"],
            [
                "unaccepted",
                "false_acceptances",
                "missing",
                "duplicates",
                "scope_errors",
                "unverified",
                "hold_age",
                "review_budget",
            ],
        )
        rows.pop()
        with self.assertRaises(ValueError):
            evaluate()
        rows.append(rows[0])
        with self.assertRaises(ValueError):
            evaluate()

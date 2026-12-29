from datetime import timedelta

from django.test import TransactionTestCase
from django.utils import timezone

from mailroom.batch import work_batch
from mailroom.capabilities import Capabilities, capabilities
from mailroom.models import Attempt, Delivery, Plan, Window
from mailroom.sdk import Rejected, Retryable, Uncertain
from mailroom.worker import expire, work


class BatchTests(TransactionTestCase):
    def setUp(self):
        plan = Plan.objects.create(tenant="t", source="s", event_id="1")
        for i in range(4):
            Delivery.objects.create(
                plan=plan,
                account="a",
                rule="r",
                operation="publish",
                target=str(i),
                payload={},
            )
        self.events = []

        class Sink:
            capabilities = Capabilities(batch_size=4, retry_owner="mailroom")

        self.sink = Sink()
        self.config = {"adapter": lambda: self.sink}
        settings = self.settings(
            MAILROOM_DESTINATIONS={("t", "a"): self.config},
            MAILROOM_OBSERVER=self.events.append,
        )
        settings.enable()
        self.addCleanup(settings.disable)

    def test_mixed(self):
        self.sink.send_batch = lambda messages: [
            None,
            Retryable(after=10),
            Rejected(),
            Uncertain(),
        ]
        self.assertEqual(capabilities("t", "a").batch_size, 4)
        self.assertEqual(
            work_batch("t", "a"),
            {"expired": 0, "accepted": 1, "retry": 1, "failed": 1, "unknown": 1},
        )
        self.assertGreater(Window.objects.get().available, timezone.now())
        self.assertEqual(len(self.events), 4)
        self.assertEqual(Attempt.objects.values("token").distinct().count(), 4)
        self.assertEqual(
            list(Delivery.objects.order_by("pk").values_list("state", flat=True)),
            ["accepted", "retry", "failed", "unknown"],
        )

    def test_expiry(self):
        def race(messages):
            Delivery.objects.update(due=timezone.now() - timedelta(minutes=2))
            expire()
            return [None] * len(messages)

        self.sink.send_batch = race
        self.assertEqual(work_batch("t", "a")["lost"], 4)
        self.assertEqual(Attempt.objects.filter(outcome="unknown").count(), 4)

    def test_constraints(self):
        self.sink.send_batch = lambda messages: [None]
        self.config["policy"] = {"quota": 1}
        with self.assertRaises(ValueError):
            work_batch("t", "a")
        self.config.clear()
        self.config["adapter"] = lambda: self.sink
        Delivery.objects.filter(target="1").update(channel="email", topic="news")
        Delivery.objects.filter(target="2").update(expires_at=timezone.now())
        self.assertEqual(
            work_batch("t", "a"), {"expired": 0, "unknown": 2, "deadline_expired": 1}
        )
        self.assertEqual(Delivery.objects.get(target="1").state, "ready")

    def test_observer_failure(self):
        with self.settings(MAILROOM_OBSERVER=lambda e: 1 / 0):
            self.assertEqual(work(lambda j: None)["accepted"], 4)

    def test_pg_independent_claim_under_plan_lock(self):
        from concurrent.futures import ThreadPoolExecutor

        from django.db import connection, transaction

        from mailroom.worker import _claim

        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL row locking")

        def claim():
            try:
                return _claim()
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
            Plan.objects.select_for_update().get()
            first = Delivery.objects.select_for_update().order_by("pk").first()
            claimed = pool.submit(claim).result(timeout=10)
            self.assertIsNotNone(claimed)
            self.assertNotEqual(claimed.pk, first.pk)

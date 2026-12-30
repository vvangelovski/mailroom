from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from mailroom.models import Attempt, Delivery, Window
from mailroom.planner import Route
from mailroom.scheduling import cancel
from mailroom.worker import Retryable, _claim, _finish, reconcile, work

from .test_preferences import EMAIL, plan, prefer

ROUTE = Route("v1", "api", "update", "customer", {"id": 1})


class Schedule(TransactionTestCase):
    def setUp(self):
        self.start = timezone.now() + timedelta(hours=1)
        self.end = self.start + timedelta(minutes=1)
        self.route = replace(ROUTE, not_before=self.start, expires_at=self.end)

    def test_window(self):
        row = plan("a", self.route).deliveries.get()
        self.assertEqual(plan("a", ROUTE).deliveries.get().not_before, self.start)
        sent = []
        work(sent.append)
        self.assertFalse(sent)
        with patch("django.utils.timezone.now", return_value=self.start):
            work(sent.append)
        self.assertEqual([job.pk for job in sent], [row.pk])
        late = plan("b", self.route).deliveries.get()
        Window.objects.create(
            tenant="north", account="api", available=self.end + timedelta(days=1)
        )
        with patch("django.utils.timezone.now", return_value=self.end):
            self.assertEqual(work()["deadline_expired"], 1)
        late.refresh_from_db()
        self.assertEqual((late.state, late.attempts, late.payload), ("expired", 0, {}))

    def test_invalid(self):
        for bad in (
            replace(ROUTE, not_before=datetime(2030, 1, 1)),
            replace(self.route, expires_at=self.start),
        ):
            with self.assertRaises(ValueError):
                plan("invalid", bad)
        old = plan("old", replace(ROUTE, expires_at=timezone.now())).deliveries.get()
        self.assertEqual((old.state, old.payload), ("expired", {}))

    def test_policy_rechecked(self):
        prefer(True)
        plan("p", replace(EMAIL, not_before=self.start))
        prefer(False)
        with patch("django.utils.timezone.now", return_value=self.start):
            self.assertEqual(work(self.fail)["suppressed"], 1)

    def test_cancel(self):
        row = plan("a", self.route).deliveries.get()
        args = {"delivery_id": row.pk, "actor": "staff", "reference": "ticket"}
        with self.assertRaises(Delivery.DoesNotExist):
            cancel(tenant="south", **args)
        with transaction.atomic():
            self.assertTrue(cancel(tenant="north", **args))
            transaction.set_rollback(True)
        row.refresh_from_db()
        self.assertEqual(row.state, "ready")
        self.assertTrue(cancel(tenant="north", **args))
        self.assertTrue(
            cancel(tenant="north", delivery_id=row.pk, actor="other", reference="other")
        )
        row.refresh_from_db()
        self.assertEqual(
            (row.state, row.payload, row.cancelled_by, row.cancellation_reference),
            ("cancelled", {}, "staff", "ticket"),
        )
        self.assertIsNone(_claim())

    def test_retry_cancel(self):
        row = plan("a", ROUTE).deliveries.get()
        job = _claim()
        _finish(job, "retry", delay=1)
        self.assertTrue(
            cancel(
                tenant="north", delivery_id=row.pk, actor="staff", reference="ticket"
            )
        )
        with patch("django.utils.timezone.now", return_value=self.end):
            self.assertIsNone(_claim())
        self.assertEqual(Attempt.objects.get().outcome, "retry")

    def test_backoff(self):
        row = plan("a", replace(ROUTE, expires_at=self.end)).deliveries.get()

        def reject(job):
            raise Retryable(after=86400)

        work(reject, limit=1)
        with patch("django.utils.timezone.now", return_value=self.end):
            self.assertEqual(work(self.fail)["deadline_expired"], 1)
        self.assertEqual(Attempt.objects.filter(delivery=row).count(), 1)

    def test_uncertain(self):
        plan("a", replace(ROUTE, expires_at=self.end))
        job = _claim()
        args = {
            "tenant": "north",
            "delivery_id": job.pk,
            "actor": "staff",
            "reference": "ticket",
        }
        self.assertFalse(cancel(**args))
        _finish(job, "unknown")
        with patch("django.utils.timezone.now", return_value=self.end):
            self.assertFalse(cancel(**args))
            reconcile(
                tenant="north", token=job.lease, accepted=False, reference="checked"
            )
        job.refresh_from_db()
        self.assertEqual((job.state, job.payload), ("expired", {}))

    @skipUnless(connection.vendor == "postgresql", "server")
    def test_claim_cancel_race(self):
        row = plan("a", ROUTE).deliveries.get()
        barrier = Barrier(2, timeout=10)

        def race(claim):
            try:
                barrier.wait()
                if claim:
                    return _claim() is not None
                return cancel(
                    tenant="north",
                    delivery_id=row.pk,
                    actor="staff",
                    reference="ticket",
                )
            finally:
                connection.close()

        with ThreadPoolExecutor(2) as pool:
            claimed, cancelled = pool.map(race, [True, False])
        self.assertNotEqual(claimed, cancelled)
        row.refresh_from_db()
        self.assertEqual(row.state, "sending" if claimed else "cancelled")
        self.assertEqual(row.attempts, int(claimed))

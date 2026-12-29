from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless

from django.db import OperationalError, connection
from django.test import TransactionTestCase
from django.utils import timezone

from mailroom.feedback import _record
from mailroom.models import Attempt, Delivery, Feedback
from mailroom.planner import Route
from mailroom.worker import _claim, _finish, expire, reconcile, work

from .test_preferences import plan, prefer

ROUTE = Route("v1", "dispatch", "send", "manager", {"inspection": 1})


class Resilience(TransactionTestCase):
    def test_noisy_tenant(self):
        for i in range(20):
            plan(str(i), ROUTE)
        plan("quiet", ROUTE, tenant="south")
        seen = []
        for _ in range(2):
            work(lambda job: seen.append(job.plan.tenant), limit=1, fair=True)
        self.assertEqual(seen, ["north", "south"])

    def test_cooldown_does_not_block_another_tenant(self):
        from datetime import timedelta

        from mailroom.models import Window

        plan("one", ROUTE)
        plan("two", ROUTE, tenant="south")
        Window.objects.create(
            tenant="north",
            account="dispatch",
            available=timezone.now() + timedelta(hours=1),
        )

        class Receiver:
            def send(self, job, key):
                pass

        with self.settings(
            MAILROOM_DESTINATIONS={("south", "dispatch"): {"adapter": Receiver}}
        ):
            self.assertEqual(work(fair=True), {"expired": 0, "accepted": 1})
        self.assertEqual(Delivery.objects.get(plan__tenant="north").state, "ready")

    def test_database_error_after_acceptance(self):
        plan("one", ROUTE)
        effects = []

        def abort(execute, sql, params, many, context):
            if effects and sql.startswith('UPDATE "mailroom_attempt"'):
                raise OperationalError("lost database connection")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(abort), self.assertRaises(OperationalError):
            work(lambda job: effects.append(job.pk))
        self.assertEqual(Delivery.objects.get().state, "sending")
        Delivery.objects.update(due=timezone.now())
        self.assertEqual(expire(), 1)
        work(self.fail)
        self.assertEqual(Delivery.objects.get().state, "unknown")
        self.assertEqual(len(effects), 1)

    def race(self, feedback):
        prefer(True)
        plan()
        job = _claim()
        _finish(job, "unknown")
        gate = Barrier(2, timeout=10)

        def resolve(i):
            try:
                gate.wait()
                if feedback and i:
                    _record("north", "smtp", "callback", job.lease, "delivered")
                    return "receipt"
                reconcile(
                    tenant="north",
                    token=job.lease,
                    accepted=True if feedback else bool(i),
                    actor=f"operator-{i}",
                    reference=f"proof-{i}",
                )
                return "won"
            except Attempt.DoesNotExist:
                return "stale"
            finally:
                connection.close()

        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(resolve, range(2)))
        attempt = Attempt.objects.get()
        if feedback:
            self.assertEqual(Feedback.objects.count(), 1)
            self.assertIn(attempt.resolved_by, ["operator-0", "mailroom.feedback"])
            self.assertEqual(Delivery.objects.get().state, "accepted")
        else:
            self.assertCountEqual(outcomes, ["won", "stale"])
            winner = outcomes.index("won")
            self.assertEqual(attempt.resolved_by, f"operator-{winner}")
            self.assertEqual(
                Delivery.objects.get().state, "accepted" if winner else "retry"
            )

    @skipUnless(connection.vendor == "postgresql", "row locks")
    def test_operators(self):
        self.race(False)

    @skipUnless(connection.vendor == "postgresql", "row locks")
    def test_feedback(self):
        self.race(True)

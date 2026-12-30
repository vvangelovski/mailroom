from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from unittest import skipUnless
from unittest.mock import Mock

from django.core.management import call_command
from django.db import connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone
from ledgerroom.django.store import DjangoStore

from mailroom.models import Attempt, Delivery, Plan
from mailroom.planner import Route, enqueue, ledger_sender
from mailroom.worker import Retryable, _claim, _finish, expire, reconcile, work

from .tests import EVENT


def routes():
    return [
        Route("v1", name, "send", "member:9", {"id": 9}) for name in ("email", "crm")
    ]


def submit(**changes):
    args = {
        "tenant": "north",
        "source": "app",
        "event_id": "e",
        "event": {"private": "never store"},
        "routes": routes,
    }
    return enqueue(**{**args, **changes})


class PlannerTests(TransactionTestCase):
    def test_frozen_and_scoped(self):
        plan = submit()
        self.assertEqual(plan, submit(routes=lambda: self.fail("unexpected replan")))
        self.assertNotIn("private", str(Plan.objects.values().get()))
        with self.assertRaises(ValueError):
            submit(event={"different": 1})
        self.assertNotEqual(plan, submit(tenant="south"))
        empty = submit(source="other", routes=list)
        self.assertFalse(submit(source="other").deliveries.exists())
        self.assertEqual(empty.deliveries.count(), 0)
        self.assertEqual(Delivery.objects.count(), 4)

    def test_atomic(self):
        with transaction.atomic():
            submit()
            with self.assertRaises(RuntimeError):
                work(Mock())
            transaction.set_rollback(True)
        with self.assertRaises(ValueError):
            submit(routes=lambda: [*routes(), Route("", "crm", "send", "a", {})])
        self.assertFalse(Plan.objects.exists())
        self.assertFalse(Delivery.objects.exists())

    def test_ledger_replay(self):
        store = DjangoStore()
        store.append(EVENT)
        sender = ledger_sender(lambda event: routes())
        self.assertEqual(store.work(send=sender)["delivered"], 1)
        sender(EVENT)
        self.assertEqual(Delivery.objects.count(), 2)

    def test_only_retry_definite_rejection(self):
        submit()
        seen = []

        def send(job):
            seen.append(job.account)
            if job.account == "crm":
                raise Retryable()

        work(send)
        work(send)
        self.assertEqual(len(seen), 2)
        for _ in range(4):
            Delivery.objects.update(due=timezone.now())
            work(send)
        self.assertEqual(seen.count("crm"), 5)
        self.assertEqual(seen.count("email"), 1)
        self.assertEqual(Delivery.objects.get(account="crm").state, "failed")
        self.assertEqual(Attempt.objects.count(), 6)

    def test_unknown_requires_evidence(self):
        submit()
        send = Mock(side_effect=TimeoutError("secret"))
        with self.settings(MAILROOM_SEND=send):
            call_command("mailroom_work", stdout=StringIO())
        work(send)
        self.assertEqual(send.call_count, 2)
        first, last = Attempt.objects.order_by("id")
        args = {"token": first.token, "accepted": True, "reference": "ticket-22"}
        with self.assertRaises(Attempt.DoesNotExist):
            reconcile(tenant="south", **args)
        reconcile(tenant="north", **args)
        with self.assertRaises(Attempt.DoesNotExist):
            reconcile(tenant="north", **args)
        reconcile(
            tenant="north", token=last.token, accepted=False, reference="ticket-23"
        )
        self.assertEqual(work(lambda job: None)["accepted"], 1)
        self.assertEqual(Delivery.objects.filter(state="accepted").count(), 2)

    def test_stale_worker_cannot_ack(self):
        submit()
        job = _claim()
        Delivery.objects.filter(pk=job.pk).update(
            due=timezone.now() - timedelta(seconds=1)
        )
        self.assertEqual(expire(), 1)
        self.assertEqual(_finish(job, "accepted"), "lost")
        self.assertEqual(Delivery.objects.get(pk=job.pk).state, "unknown")

    @skipUnless(connection.vendor == "postgresql", "requires PostgreSQL")
    def test_parallel_planning_and_dispatch(self):
        def run(fn):
            try:
                fn()
            finally:
                connections.close_all()

        sent = []
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(run, [submit] * 32))
            list(pool.map(run, [lambda: work(lambda job: sent.append(job.pk))] * 8))
        self.assertEqual(Plan.objects.count(), 1)
        self.assertEqual(len(set(sent)), 2)
        self.assertEqual(len(sent), 2)

import os
from datetime import timedelta
from time import perf_counter
from unittest.mock import Mock, patch

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from mailroom.models import Attempt, Delivery, Window
from mailroom.planner import Route
from mailroom.sdk import Adapter, Policy, Rejected, Retryable, Uncertain, check_adapter
from mailroom.worker import work

from .test_preferences import plan

route = Route("v1", "crm", "update", "user", {"id": 42})


class Fake:
    def __init__(self, case):
        self.case = case

    def deliver(self, msg):
        if self.case == "rejected":
            raise Rejected
        if self.case == "retryable":
            raise Retryable
        if self.case in ("unknown", "confirmed"):
            raise Uncertain

    def observed(self, msg):
        return self.case == "confirmed"


def config(provider, **policy):
    return {
        (tenant, "crm"): {
            "adapter": Adapter,
            "options": {"provider": provider},
            "policy": policy,
        }
        for tenant in ("north", "south")
    }


class SDK(TransactionTestCase):
    def test_receipt_contract(self):
        from mailroom.sdk import Receipt

        class Remote(Fake):
            def observed(self, msg):
                raise AssertionError("Do not fall back to a boolean")

            def lookup_receipt(self, msg):
                if self.case == "confirmed":
                    return Receipt(msg.idempotency_key, "record-42")
                return None

        check_adapter(Remote, plan("one", route).deliveries.get())

    def test_contract(self):
        job = plan("one", route).deliveries.get()
        check_adapter(Fake, job)
        with self.assertRaises(AssertionError):
            check_adapter(lambda _: Fake("accepted"), job)
        provider = Mock()
        provider.deliver.return_value = False
        provider.observed.return_value = 1
        with self.settings(MAILROOM_DESTINATIONS=config(provider)):
            self.assertEqual(work()["unknown"], 1)
        self.assertEqual(work()["expired"], 0)
        with self.assertRaises(ValueError):
            Policy(quota=-1)

    def test_quota(self):
        for n in range(4):
            plan(str(n), route)
        plan("other", route, tenant="south")
        with self.settings(
            MAILROOM_DESTINATIONS=config(Fake("accepted"), quota=2, period=30)
        ):
            self.assertEqual(work()["accepted"], 3)
            self.assertEqual(work(), {"expired": 0})
            with patch(
                "django.utils.timezone.now",
                return_value=timezone.now() + timedelta(seconds=31),
            ):
                self.assertEqual(work()["accepted"], 2)
        self.assertEqual(Attempt.objects.count(), 5)

    def test_circuit(self):
        for n in range(5):
            plan(str(n), route)
        with self.settings(
            MAILROOM_DESTINATIONS=config(
                Fake("retryable"), failure_limit=2, cooldown=20
            )
        ):
            self.assertEqual(work()["retry"], 2)
            self.assertEqual(work(), {"expired": 0})
        with (
            self.settings(
                MAILROOM_DESTINATIONS=config(
                    Fake("accepted"), failure_limit=2, cooldown=20
                )
            ),
            patch(
                "django.utils.timezone.now",
                return_value=timezone.now() + timedelta(seconds=21),
            ),
        ):
            self.assertEqual(work()["accepted"], 5)
        self.assertEqual(Window.objects.get().failures, 0)

    def test_outages(self):
        count = int(os.getenv("MAILROOM_BATCH", "12"))
        start = perf_counter()
        seen = set()

        class Receiver:
            def deliver(self, msg):
                if msg.idempotency_key in seen:
                    raise AssertionError("Duplicate acceptance")
                seen.add(msg.idempotency_key)

        for n in range(count):
            plan(str(n), route)
        for round_no in range(3):
            provider = Fake("retryable") if round_no < 2 else Receiver()
            with (
                self.settings(MAILROOM_DESTINATIONS=config(provider)),
                patch(
                    "django.utils.timezone.now",
                    return_value=timezone.now() + timedelta(minutes=round_no),
                ),
            ):
                result = work(limit=count + 1)
                self.assertEqual(result["retry" if round_no < 2 else "accepted"], count)
        self.assertEqual(len(seen), count)
        self.assertEqual(
            Delivery.objects.filter(state="accepted", attempts=3).count(), count
        )
        self.assertEqual(Attempt.objects.count(), 3 * count)
        print(
            connection.vendor,
            count,
            "deliveries",
            3 * count,
            "attempts",
            round(perf_counter() - start, 2),
            "s",
        )

    def test_upgrade(self):
        plan("upgrade", route)
        with self.settings(MAILROOM_DESTINATIONS=config(Fake("retryable"))):
            work()
        before = Delivery.objects.get()
        executor = MigrationExecutor(connection)
        old = [("mailroom", "0007_delivery_windows")]
        try:
            executor.migrate(old)
            window = (
                executor.loader.project_state(old)
                .apps.get_model("mailroom", "Window")
                .objects.get()
            )
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
        self.assertEqual(Window.objects.get().available, window.available)
        self.assertEqual(Window.objects.get().used, 0)
        self.assertEqual(Delivery.objects.get(pk=before.pk).state, "retry")

    def test_public_surface(self):
        from mailroom import api
        from mailroom.planner import enqueue

        self.assertIs(api.enqueue, enqueue)
        self.assertIs(api.work, work)
        self.assertIs(api.Adapter, Adapter)
        self.assertEqual(
            set(api.__all__),
            {
                "deliver",
                "enqueue_many",
                "enqueue_revision",
                "RevisionBlocked",
                "quarantine",
                "poison_queue",
                "Adapter",
                "Message",
                "Policy",
                "Provider",
                "Receipt",
                "Rejected",
                "Retryable",
                "Uncertain",
                "check_adapter",
                "Notification",
                "Route",
                "enqueue",
                "work",
                "reconcile",
                "metrics",
                "decisions",
                "observe",
                "redact",
            },
        )
        with self.assertRaises(ValueError):
            Retryable(after=-3)

    def test_retry_identity(self):
        calls = []

        class Receiver:
            def deliver(self, msg):
                calls.append(msg.idempotency_key)
                self.assert_payload(msg)
                if len(calls) == 1:
                    raise Retryable(after=30)

            def assert_payload(self, msg):
                if msg.payload.pop("id") != 42:
                    raise AssertionError

        plan("first", route)
        with self.settings(
            MAILROOM_DESTINATIONS=config(Receiver(), failure_limit=1, cooldown=5)
        ):
            self.assertEqual(work()["retry"], 1)
            with patch(
                "django.utils.timezone.now",
                return_value=timezone.now() + timedelta(seconds=10),
            ):
                self.assertEqual(work(), {"expired": 0})
            with patch(
                "django.utils.timezone.now",
                return_value=timezone.now() + timedelta(seconds=31),
            ):
                self.assertEqual(work()["accepted"], 1)
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(Delivery.objects.get().payload, {"id": 42})

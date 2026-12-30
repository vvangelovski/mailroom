from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.core import mail
from django.core.mail import EmailMessage
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from mailroom import deliver
from mailroom.api import (
    RevisionBlocked,
    Route,
    enqueue,
    enqueue_many,
    enqueue_revision,
    poison_queue,
    quarantine,
    work,
)
from mailroom.checks import configuration
from mailroom.development import Mailbox
from mailroom.email import PlainText, QueueBackend
from mailroom.models import Attempt, Delivery, Plan, Window
from mailroom.sdk import Message, Rejected, Retryable, Uncertain, check_batch
from mailroom.telemetry import Prometheus, capacity, observers
from mailroom.worker import _claim, _finish, expire


def route(i="one"):
    return Route("v1", "dispatch", "send", i, {"id": i})


def plan(i="one"):
    return enqueue(
        tenant="north", source="orders", event_id=i, event={}, routes=lambda: [route(i)]
    )


class Beta(TransactionTestCase):
    def test_declared(self):
        config = {
            "approved": {
                "tenant": lambda obj: "north",
                "identity": str,
                "snapshot": lambda obj: {"id": obj},
                "routes": {"dispatch": route},
            }
        }
        with self.settings(MAILROOM_EVENTS=config):
            first = deliver(event="approved", instance="abc", destinations=["dispatch"])
            self.assertEqual(
                first,
                deliver(event="approved", instance="abc", destinations=["dispatch"]),
            )
            with self.assertRaises(ValueError):
                deliver(event="approved", instance="abc", destinations=["foreign"])
            with self.assertRaises(ValueError):
                deliver(
                    event="approved",
                    instance="def",
                    event_id="abc",
                    destinations=["dispatch"],
                )
        self.assertEqual(Delivery.objects.count(), 1)

    def test_bulk(self):
        calls = []

        def factory():
            calls.append(True)
            return [route()]

        events = [("b", {}, factory), ("a", {}, factory), ("b", {}, factory)]

        def submit(rows):
            return enqueue_many(tenant="t", source="s", events=rows)

        first = submit(events)
        self.assertEqual(first, submit(events))
        self.assertEqual(first[0], first[2])
        self.assertEqual(len(calls), 2)
        with self.assertRaises(ValueError):
            submit([("new", {}, factory), ("a", {"changed": 1}, factory)])
        with self.assertRaises(ValueError):
            submit([("new", {}, factory), ("new2", {}, lambda: [route("")])])
        self.assertEqual(Plan.objects.count(), 2)

    def test_revisions(self):
        def submit(n, target="one"):
            return enqueue_revision(
                tenant="north", stream="order", revision=n, route=route(target)
            )

        first = submit(1)
        self.assertEqual(first, submit(1))
        with self.assertRaises(ValueError):
            submit(1, "changed")
        with self.assertRaises(RevisionBlocked):
            submit(2)
        work(lambda job: None)
        submit(2)
        with self.assertRaises(RevisionBlocked):
            submit(1)
        with self.assertRaises(RevisionBlocked):
            submit(4)

    def test_recovery(self):
        with self.settings(DEBUG=True):
            box = Mailbox("lost")
            with self.settings(
                MAILROOM_DESTINATIONS={("north", "dispatch"): {"adapter": lambda: box}}
            ):
                plan()
                self.assertEqual(work()["unknown"], 1)
                for day in range(1, 31):
                    with patch(
                        "mailroom.worker.timezone.now",
                        return_value=timezone.now() + timedelta(days=day),
                    ):
                        self.assertEqual(work(), {"expired": 0})
                self.assertEqual(len(box.messages), 1)
                with self.assertRaises(Delivery.DoesNotExist):
                    quarantine(
                        tenant="north",
                        delivery_id=Delivery.objects.get().pk,
                        actor="ops",
                        reference="ticket",
                    )

    def test_adaptive(self):
        with self.settings(DEBUG=True):
            box = Mailbox("throttled")
            config = {
                ("north", "dispatch"): {
                    "adapter": lambda: box,
                    "policy": {"adaptive_max": 120, "backoff": 20},
                }
            }
            with self.settings(MAILROOM_DESTINATIONS=config):
                for n in range(3):
                    plan(str(n))
                now = timezone.now()
                for seconds, wait in ((0, 30), (30, 40), (70, 80)):
                    stamp = now + timedelta(seconds=seconds)
                    with patch("mailroom.worker.timezone.now", return_value=stamp):
                        self.assertEqual(work()["retry"], 1)
                        self.assertEqual(
                            Window.objects.get().available,
                            stamp + timedelta(seconds=wait),
                        )
                box.scenario = "accepted"
                with patch(
                    "mailroom.worker.timezone.now",
                    return_value=now + timedelta(hours=2),
                ):
                    self.assertEqual(work()["accepted"], 3)
                self.assertEqual(Window.objects.get().failures, 0)

    def test_poison(self):
        first = plan()
        plan("next")

        def send(job):
            if job.plan == first:
                raise Rejected()

        self.assertEqual(work(send)["accepted"], 1)
        pk = poison_queue("north").get()["pk"]
        with self.assertRaises(Delivery.DoesNotExist):
            quarantine(
                tenant="south", delivery_id=pk, actor="staff", reference="ticket"
            )
        quarantine(tenant="north", delivery_id=pk, actor="staff", reference="ticket")
        self.assertFalse(poison_queue("north").exists())
        self.assertEqual(Delivery.objects.get(pk=pk).state, "failed")

    def test_leases(self):
        plan()
        job = _claim(True)
        Delivery.objects.update(due=timezone.now() - timedelta(hours=2))
        self.assertEqual(expire(), 1)
        self.assertEqual(_finish(job, "accepted"), "lost")
        self.assertEqual(Attempt.objects.get().outcome, "unknown")

    def test_telemetry(self):
        prom = Prometheus()
        with self.settings(MAILROOM_OBSERVER=observers(lambda e: 1 / 0, prom)):
            plan()
            work(lambda job: None)
            plan("pending")
        summary = capacity(
            tenant="north",
            account="dispatch",
            per_second=10,
            attempt_micros=2,
            read_micros=1,
            reads=3,
        )
        self.assertEqual(summary["drain_seconds"], 1)
        self.assertEqual(summary["estimated_micros"], 5)
        self.assertIn(
            'mailroom_delivery_total{outcome="accepted",batch_size="1"} 1',
            prom.render(),
        )
        self.assertNotIn("north", prom.render())

    def test_batch_contract(self):
        class Fixture:
            def send_batch(self, messages):
                return [None, Retryable(), Rejected(), Uncertain()]

        check_batch(
            lambda case: Fixture(),
            [Message("t", "a", "op", "team", {}, str(i)) for i in range(4)],
        )

    def test_email(self):
        config = {
            "tenant": "t",
            "account": "email",
            "sender": "from@example.org",
            "topic": "notice",
            "default_enabled": True,
        }
        destinations = {
            ("t", "email"): {
                "adapter": PlainText,
                "options": {"backend": "django.core.mail.backends.locmem.EmailBackend"},
            }
        }
        with self.settings(
            MAILROOM_EMAIL=config,
            MAILROOM_DESTINATIONS=destinations,
            EMAIL_BACKEND="mailroom.email.QueueBackend",
        ):
            self.assertEqual(configuration(), [])
            self.assertEqual(
                mail.send_mail(
                    "Message", "Example", config["sender"], ["to@example.org"]
                ),
                1,
            )
            self.assertEqual(len(mail.outbox), 0)
            self.assertEqual(work()["accepted"], 1)
            self.assertEqual(mail.outbox[0].body, "Example")
            with self.assertRaises(ValueError):
                QueueBackend().send_messages(
                    [
                        EmailMessage(
                            "X",
                            "Y",
                            config["sender"],
                            ["a@example.org", "b@example.org"],
                        )
                    ]
                )
            with self.assertRaises(TypeError):
                PlainText(backend="mailroom.email.QueueBackend")
        with self.settings(MAILROOM_DESTINATIONS={"wrong": {}}):
            self.assertEqual(configuration()[0].id, "mailroom.E002")


class Upgrade(TransactionTestCase):
    def test_leased_and_held(self):
        older = [("mailroom", "0011_pending_order")]
        executor = MigrationExecutor(connection)
        try:
            executor.migrate(older)
            apps = executor.loader.project_state(older).apps
            p = apps.get_model("mailroom", "Plan").objects.create(
                tenant="north", source="s", event_id="1", fingerprint="x"
            )
            for state in ("sending", "unknown", "ready"):
                token = uuid4()
                job = apps.get_model("mailroom", "Delivery").objects.create(
                    plan=p,
                    account="dispatch",
                    target=state,
                    operation="send",
                    rule="v1",
                    state=state,
                    payload={},
                    lease=token if state == "sending" else None,
                    attempts=int(state != "ready"),
                    due=timezone.now()
                    + timedelta(hours=1 if state == "sending" else -1),
                )
                if state != "ready":
                    apps.get_model("mailroom", "Attempt").objects.create(
                        delivery=job, token=token, outcome=state
                    )
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes("mailroom"))
        self.assertEqual(work(lambda job: None)["accepted"], 1)
        self.assertEqual(
            Delivery.objects.get(state="sending").lease,
            Attempt.objects.get(outcome="sending").token,
        )
        self.assertEqual(Delivery.objects.filter(state="unknown").count(), 1)


class ExtendedOutage(TransactionTestCase):
    def test_month_of_throttles_and_independent_progress(self):
        class Blocked:
            def send(self, job, identity):
                raise Retryable(after=86400)

        delivered = []

        class Healthy:
            def send(self, job, identity):
                delivered.append(identity)

        config = {
            ("north", "dispatch"): {"adapter": Blocked, "policy": {"attempts": 10}},
            ("north", "backup"): {"adapter": Healthy},
        }
        start = timezone.now() + timedelta(minutes=1)
        with self.settings(MAILROOM_DESTINATIONS=config):
            for day in range(30):
                with patch(
                    "django.utils.timezone.now",
                    return_value=start + timedelta(days=day),
                ):
                    enqueue(
                        tenant="north",
                        source="outage",
                        event_id=str(day),
                        event={},
                        routes=lambda: [
                            route(),
                            Route("v1", "backup", "notify", "desk", {}),
                        ],
                    )
                    self.assertEqual(work()["accepted"], 1)
                    self.assertEqual(len(delivered), day + 1)
        self.assertEqual(len(set(delivered)), 30)
        self.assertEqual(
            Attempt.objects.filter(delivery__account="dispatch").count(), 30
        )
        self.assertFalse(
            Delivery.objects.filter(account="dispatch", state="accepted").exists()
        )
        self.assertFalse(Window.objects.exclude(owner=None).exists())

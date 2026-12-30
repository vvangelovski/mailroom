"""Matched delivery faults for inspections and finance approvals. Local file broker."""

import json
import os
from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from celery import Celery
from celery.contrib.testing.worker import start_worker
from django import VERSION
from django.db import connection, transaction
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext
from jobs.delivery_benchmark import Dispatch, Receiver, WorkerStopped
from jobs.models import Event, Notice
from jobs.tests import Fixture, command

from mailroom.api import Retryable

if VERSION >= (6, 0):
    from django.tasks import task
else:
    from django_tasks import task

FAULTS = ("ok", "throttle", "lost_reply", "crash", "delayed", "superseded", "no_write")
STRATEGIES = ("callback", "outbox", "celery", "tasks", "mailroom")
_receiver = ContextVar("comparison_receiver")


@task
def immediate(event, recipient):
    receiver = _receiver.get()
    try:
        receiver.send(event, recipient, str(event))
    except (TimeoutError, Retryable, WorkerStopped):
        receiver.send(event, recipient, str(event))
    return event


class MeasuredReceiver(Receiver):
    reads = 0
    deduplicate = False

    def send(self, event, recipient, key):
        if self.deduplicate and any(identity == key for _, _, identity in self.effects):
            self.calls += 1
            return
        return super().send(event, recipient, key)

    def lookup_receipt(self, message):
        self.reads += 1
        return super().lookup_receipt(message)


class Comparison(Fixture, TransactionTestCase):
    workload = "maintenance"

    def event(self):
        return Event.objects.get()

    def baseline(self, strategy):
        return Dispatch.baseline(self, strategy)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.reports = []
        spool = cls.enterClassContext(TemporaryDirectory())
        app = Celery(
            "comparison",
            broker="filesystem://",
            backend="cache+memory://",
            set_as_current=False,
        )
        app.conf.update(
            broker_transport_options={
                "polling_interval": 0.03,
                "data_folder_in": spool,
                "data_folder_out": spool,
                "control_folder": spool,
            },
            worker_prefetch_multiplier=1,
        )

        @app.task(bind=True, max_retries=1, acks_late=True, shared=False)
        def notify(task, event, manager):
            try:
                cls.receiver.send(event, manager, str(event))
            except (TimeoutError, Retryable, WorkerStopped) as exc:
                # One retry in place of broker redelivery. No worker is killed here.
                raise task.retry(exc=exc, countdown=0)
            return event

        cls.notify = notify
        cls.enterClassContext(
            start_worker(
                app,
                pool="solo",
                concurrency=1,
                perform_ping_check=False,
                loglevel="ERROR",
            )
        )
        cls.addClassCleanup(cls.save_report)

    @classmethod
    def save_report(cls):
        if len(cls.reports) != 2 * len(FAULTS) * len(STRATEGIES):
            return
        print("COMPARISON " + json.dumps(cls.reports), flush=True)
        if folder := os.getenv("MAILROOM_REPORTS"):
            (
                Path(folder) / f"comparison-{cls.workload}-{connection.vendor}.json"
            ).write_text(json.dumps(cls.reports, indent=2) + "\n")

    def queued(self):
        results = []

        def schedule(**kwargs):
            def submit():
                event = Event.objects.get()
                results.append(self.submit_task(event.pk, event.job.manager))

            transaction.on_commit(submit)

        with patch("jobs.rooms.enqueue", schedule):
            self.accepted(command())
        self.assertEqual(len(results), 1)
        pk = self.result(results[0])
        Notice.objects.create(event_id=pk, recipient=self.lead, identity=str(pk))
        return "accepted"

    def submit_task(self, event, recipient):
        if not self.inline:
            return self.notify.delay(event, recipient)
        token = _receiver.set(self.remote)
        try:
            return immediate.enqueue(event, recipient)
        finally:
            _receiver.reset(token)

    def result(self, result):
        if self.inline:
            return result.return_value
        return result.get(timeout=12, interval=0.025, disable_sync_subtasks=False)

    def compare(self, strategy, fault, deduplicate):
        self.inline = strategy == "tasks"
        self.remote = type(self).receiver = MeasuredReceiver(fault)
        self.remote.deduplicate = deduplicate
        start = perf_counter()
        with CaptureQueriesContext(connection) as queries:
            if strategy in ("celery", "tasks"):
                state = self.queued()
            elif strategy == "mailroom":
                state = Dispatch.dispatch(self, fault)
            else:
                state = self.baseline(strategy)
        elapsed = perf_counter() - start
        event = self.event()
        effects = self.remote.effects
        for pk, recipient, _ in effects:
            self.assertEqual((pk, recipient), (event.pk, self.lead))
        uncertain = fault in {"lost_reply", "crash", "delayed", "superseded"}
        expected = 1
        if strategy == "callback" and fault in {"throttle", "no_write"}:
            expected = 0
        elif (
            strategy in {"outbox", "celery", "tasks"} and uncertain and not deduplicate
        ):
            expected = 2
        elif strategy == "mailroom" and fault == "no_write":
            expected = 0
        self.assertEqual(len(effects), expected)
        if strategy == "callback":
            self.assertEqual(state, "accepted" if fault == "ok" else "unacknowledged")
        elif strategy == "mailroom" and fault in {"no_write", "superseded"}:
            self.assertEqual(state, "unknown")
        else:
            self.assertEqual(state, "accepted")
        self.reports.append(
            {
                "workload": self.workload,
                "task_api": "django.tasks" if VERSION >= (6, 0) else "django_tasks",
                "strategy": strategy,
                "deduplicate": deduplicate,
                "fault": fault,
                "ms": round(elapsed * 1000, 2),
                "queries": len(queries),
                "writes": self.remote.calls,
                "reads": self.remote.reads,
                "state": state,
                "effects": len(effects),
                "duplicates": max(0, len(effects) - 1),
                "missing": int(not effects),
                "false_accept": int(state == "accepted" and not effects),
                "unacknowledged": int(bool(effects) and state != "accepted"),
            }
        )


for strategy in STRATEGIES:
    for fault in FAULTS:
        for deduplicate in (False, True):
            setattr(
                Comparison,
                f"test_{strategy}_{fault}_dedup_{deduplicate}",
                lambda self, s=strategy, f=fault, d=deduplicate: self.compare(s, f, d),
            )


class Procurement(Comparison):
    """One supplier notification per finance approval, even on command replay."""

    workload = "flowroom" if os.getenv("PROCUREMENT") else "procurement"

    def setUp(self):
        from .procurement.models import Purchase

        TransactionTestCase.setUp(self)
        self.lead = 42
        if os.getenv("PROCUREMENT"):
            from flowroom.models import Actor
            from flowroom.service import act, submit

            Actor.objects.create(name="finance", role="finance")
            self.purchase = submit({"high": False, "cents": 300000})
            act(self.purchase.pk, 1, "finance", "claim")
        else:
            self.purchase = Purchase.objects.create(cents=300000)
            self.purchase.act(1, "finance", "claim")

    def event(self):
        from .procurement.models import Approval

        return Approval.objects.get()

    @transaction.atomic
    def approve(self, publish):
        from .procurement.models import Approval

        if Approval.objects.filter(purchase_id=self.purchase.pk).exists():
            return
        if os.getenv("PROCUREMENT"):
            from flowroom.models import Event as FlowEvent
            from flowroom.service import act

            act(self.purchase.pk, 2, "finance", "approve")
            self.assertTrue(
                FlowEvent.objects.filter(
                    purchase_id=self.purchase.pk, action="approve"
                ).exists()
            )
        else:
            self.assertTrue(self.purchase.act(2, "finance", "approve"))
        approval = Approval.objects.create(
            purchase_id=self.purchase.pk, recipient=self.lead
        )
        publish(approval)

    def accepted(self, cmd):
        from mailroom.api import Route, enqueue

        def plan(approval):
            enqueue(
                tenant="north",
                source="purchase",
                event_id=str(approval.pk),
                event={"purchase": approval.purchase_id},
                routes=lambda: [
                    Route(
                        "v1",
                        "dispatch",
                        "supplier",
                        str(approval.recipient),
                        {"event": approval.pk},
                    )
                ],
            )

        for _ in range(2):
            self.approve(plan)

    def queued(self):
        results = []

        def publish(event):
            transaction.on_commit(
                lambda: results.append(self.submit_task(event.pk, event.recipient))
            )

        for _ in range(2):
            self.approve(publish)
        self.assertEqual(len(results), 1)
        self.assertEqual(
            self.result(results[0]),
            self.event().pk,
        )
        self.acknowledge(self.event())
        return "accepted"

    def acknowledge(self, event):
        event.acknowledged = True
        event.save(update_fields=["acknowledged"])

    def baseline(self, strategy):
        from .procurement.models import Approval

        def send(event):
            try:
                self.remote.send(event.pk, event.recipient, str(event.pk))
            except (TimeoutError, Retryable, WorkerStopped):
                return
            self.acknowledge(event)

        def publish(event):
            if strategy == "callback":
                transaction.on_commit(lambda: send(event))

        for _ in range(2):
            self.approve(publish)
        if strategy == "outbox":
            for _ in range(2):
                for event in Approval.objects.filter(acknowledged=False):
                    send(event)
        return "accepted" if self.event().acknowledged else "unacknowledged"

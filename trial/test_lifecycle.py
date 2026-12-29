import json
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from mailroom.models import Attempt, Delivery, Feedback, Plan, RestoreBatch
from mailroom.planner import Route
from mailroom.worker import reconcile, work

from .test_preferences import plan

ROUTE = Route("v1", "dispatch", "send", "manager", {"inspection": 1})


class Lifecycle(TransactionTestCase):
    def invoke(self, action, **kwargs):
        return json.loads(
            call_command(
                "mailroom_lifecycle",
                action,
                tenant="north",
                stdout=StringIO(),
                **kwargs,
            )
        )

    def test_archive(self):
        job = plan("old", ROUTE).deliveries.get()
        other = plan("foreign", ROUTE, tenant="south").deliveries.get()
        work(lambda job: None)
        Delivery.objects.update(due=timezone.now() - timedelta(days=30))
        plan("pending", ROUTE)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "batch.json"
            options = {"days": 14, "output": str(path)}
            self.assertEqual(self.invoke("archive", **options)["ids"], [job.pk])
            self.assertFalse(path.exists())
            path.write_text("existing")
            with self.assertRaises(CommandError):
                self.invoke("archive", apply=True, **options)
            self.assertEqual(path.read_text(), "existing")
            path.unlink()
            with (
                patch("os.fsync", side_effect=OSError),
                self.assertRaises(CommandError),
            ):
                self.invoke("archive", apply=True, **options)
            job.refresh_from_db()
            self.assertTrue(job.payload)
            self.invoke("archive", apply=True, **options)
            item = json.loads(path.read_text())["deliveries"][0]
            self.assertEqual(item["payload"], job.payload)
            self.assertEqual(item["attempts"][0]["outcome"], "accepted")
            self.assertEqual(self.invoke("archive", **options)["count"], 0)
        job.refresh_from_db()
        other.refresh_from_db()
        self.assertFalse(job.payload)
        self.assertTrue(other.payload)
        self.assertEqual(plan("old", ROUTE).deliveries.get().pk, job.pk)

    def test_recent_feedback_protected(self):
        job = plan("one", ROUTE).deliveries.get()
        work(lambda job: None)
        Delivery.objects.update(due=timezone.now() - timedelta(days=30))
        Feedback.objects.create(
            attempt=job.attempt_set.get(),
            account=job.account,
            tenant="north",
            kind="accepted",
            event_id="late",
        )
        self.assertEqual(self.invoke("archive", days=1)["count"], 0)

    def test_restore(self):
        job = plan("old", ROUTE).deliveries.get()
        plan("other", ROUTE, tenant="south")
        options = {"actor": "ops", "reference": "restore-1", "apply": True}
        with self.assertRaises(CommandError):
            self.invoke("quarantine", **options)
        with self.settings(MAILROOM_PAUSED=True):
            self.assertEqual(work(self.fail), {"paused": 1})
            self.assertEqual(self.invoke("quarantine", **options)["ids"], [job.pk])
            self.assertEqual(self.invoke("quarantine", **options)["count"], 0)
        seen = []
        work(lambda job: seen.append(job.plan.tenant))
        self.assertEqual(seen, ["south"])
        job.refresh_from_db()
        self.assertEqual((job.state, job.attempts), ("unknown", 0))
        hold = job.attempt_set.get()
        self.assertEqual(hold.restore_batch, RestoreBatch.objects.get())
        self.assertEqual(hold.finished, hold.started)
        reconcile(
            tenant="north",
            token=hold.token,
            accepted=False,
            actor="reviewer",
            reference="verified-no-write",
        )
        work(lambda job: seen.append(job.plan.tenant))
        self.assertEqual(seen, ["south", "north"])

    def test_upgrade_from_incident_release(self):
        older = [("mailroom", "0009_incident_audit")]
        executor = MigrationExecutor(connection)
        try:
            executor.migrate(older)
            apps = executor.loader.project_state(older).apps
            p = apps.get_model("mailroom", "Plan").objects.create(
                tenant="north", source="lab", event_id="one", fingerprint="x"
            )
            apps.get_model("mailroom", "Delivery").objects.create(
                plan=p,
                account="dispatch",
                operation="send",
                target="manager",
                payload={"old": 1},
                rule="v1",
            )
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
        seen = []
        work(lambda job: seen.append(job.payload))
        work(self.fail)
        self.assertEqual(seen, [{"old": 1}])
        self.assertEqual(Attempt.objects.count(), 1)

    def test_restore_older_snapshot_after_remote_write(self):
        from django.core import serializers

        from mailroom.destinations import key

        job = plan("before", ROUTE).deliveries.get()
        # Only this synthetic snapshot is rolled back. The external journal survives.
        snapshot = serializers.serialize("json", [job.plan, job])
        journal = []
        work(lambda delivery: journal.append(key(delivery)))
        Attempt.objects.all().delete()
        Delivery.objects.all().delete()
        Plan.objects.all().delete()
        with self.settings(MAILROOM_PAUSED=True):
            for record in serializers.deserialize("json", snapshot):
                record.save()
            self.invoke("quarantine", actor="ops", reference="incident", apply=True)
        work(self.fail)
        held = Attempt.objects.get()
        self.assertEqual(journal, [key(held.delivery)])
        reconcile(
            tenant="north",
            token=held.token,
            accepted=True,
            actor="ops",
            reference="remote-proof",
        )
        work(self.fail)
        self.assertEqual(Delivery.objects.get().state, "accepted")
        self.assertEqual(len(journal), 1)

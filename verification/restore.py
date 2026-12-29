"""Restore an entire disposable lab database after an unrecorded remote effect."""

import json
import os
import sqlite3
import subprocess
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from django.core.management import call_command
from django.db import connection
from django.test import TransactionTestCase
from jobs.models import Event
from jobs.tests import Fixture, command

from mailroom.api import Route, enqueue, reconcile, work
from mailroom.models import Attempt, Delivery, RestoreBatch


class Restore(Fixture, TransactionTestCase):
    def backup(self, path):
        if connection.vendor == "sqlite":
            target = sqlite3.connect(path)
            try:
                connection.connection.backup(target)
            finally:
                target.close()
        else:
            # Only operate on Django's disposable maintenance test database.
            self.assertEqual(connection.settings_dict["NAME"], "test_maintenance")
            subprocess.run(
                ["pg_dump", "-Fc", "-f", str(path), "test_maintenance"], check=True
            )

    def restore(self, path):
        if connection.vendor == "sqlite":
            source = sqlite3.connect(path)
            try:
                source.backup(connection.connection)
                self.assertEqual(
                    connection.connection.execute("PRAGMA integrity_check").fetchone(),
                    ("ok",),
                )
            finally:
                source.close()
        else:
            self.assertEqual(connection.settings_dict["NAME"], "test_maintenance")
            fresh = "test_mailroom_" + uuid4().hex
            subprocess.run(["createdb", fresh], check=True)
            self.addCleanup(self.drop_clone, fresh)
            subprocess.run(
                [
                    "pg_restore",
                    "--single-transaction",
                    "--no-owner",
                    "-d",
                    fresh,
                    str(path),
                ],
                check=True,
            )
            connection.close()
            connection.settings_dict["NAME"] = fresh
            connection.ensure_connection()

    def drop_clone(self, fresh):
        connection.close()
        connection.settings_dict["NAME"] = "test_maintenance"
        subprocess.run(["dropdb", fresh], check=True)

    def test_snapshot_gap(self):
        journal = []

        def send(job):
            journal.append((job.plan.tenant, job.plan.event_id, job.target))

        def extra(tenant):
            enqueue(
                tenant=tenant,
                source="restore",
                event_id=tenant,
                event={},
                routes=lambda: [Route("v1", "dispatch", "notify", "team", {})],
            )

        def quarantine(tenant):
            return json.loads(
                call_command(
                    "mailroom_lifecycle",
                    "quarantine",
                    tenant=tenant,
                    actor="reviewer",
                    reference="backup-1",
                    apply=True,
                    stdout=StringIO(),
                )
            )["count"]

        extra("before")
        work(send)
        self.accepted(command())
        extra("south")
        event_pk = Event.objects.get().pk
        with TemporaryDirectory() as folder:
            path = Path(folder) / "snapshot"
            self.backup(path)
            self.assertEqual(work(send, limit=1)["accepted"], 1)
            self.assertEqual(journal[-1][0], "north")
            self.assertEqual(Attempt.objects.count(), 2)
            started = perf_counter()
            with self.settings(MAILROOM_PAUSED=True):
                self.restore(path)
                self.assertEqual(Event.objects.get().pk, event_pk)
                self.assertEqual(Attempt.objects.count(), 1)
                self.assertEqual(work(send), {"paused": 1})
                for tenant in ("north", "south"):
                    self.assertEqual(quarantine(tenant), 1)
                    self.assertEqual(quarantine(tenant), 0)
                self.assertEqual(RestoreBatch.objects.count(), 2)
                self.assertEqual(Delivery.objects.filter(state="unknown").count(), 2)
                self.assertEqual(
                    Delivery.objects.get(plan__tenant="before").state, "accepted"
                )
            self.assertEqual(work(send), {"expired": 0})
            self.assertEqual(len(journal), 2)
            for row in Delivery.objects.filter(state="unknown").select_related("plan"):
                identity = (row.plan.tenant, row.plan.event_id, row.target)
                # This fixture has an exhaustive independent receiver journal
                # and no surviving workers. A missing API result is insufficient.
                reconcile(
                    tenant=row.plan.tenant,
                    token=row.attempt_set.get().token,
                    accepted=identity in journal,
                    actor="reviewer",
                    reference="journal-1",
                )
            self.assertEqual(work(send)["accepted"], 1)
            self.assertEqual(journal[-1][0], "south")
            self.assertEqual(len(set(journal)), 3)
            self.assertEqual(Delivery.objects.filter(state="accepted").count(), 3)
            report = {
                "database": connection.vendor,
                "backup_bytes": path.stat().st_size,
                "restore_and_review_ms": round((perf_counter() - started) * 1000, 2),
                "quarantined": 2,
                "confirmed": 1,
                "released": 1,
                "effects": len(journal),
                "duplicates": len(journal) - len(set(journal)),
            }
            print("RESTORE " + json.dumps(report))
            if out := os.getenv("MAILROOM_REPORTS"):
                (Path(out) / f"restore-{connection.vendor}.json").write_text(
                    json.dumps(report, indent=2) + "\n"
                )

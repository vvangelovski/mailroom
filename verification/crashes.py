"""Real process loss on both sides of the claim and completion commits."""

import json
import os
from datetime import timedelta
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from jobs.tests import command

from mailroom.models import Attempt, Delivery
from mailroom.worker import work

from .maintenance import InspectionProcess


class Crashes(InspectionProcess):
    def check(self, point):
        self.accepted(command())
        self.addresses = {"boundary": point}
        proc, line = self.worker()
        self.assertEqual(proc.wait(timeout=10), 77)
        child = json.loads(line)
        effects = len(child["journal"])
        if effects:
            self.assertEqual(child["journal"], [Delivery.objects.get().pk])
        self.assertEqual(effects, int(point not in ("uncommitted_claim", "claimed")))
        pending = point in ("claimed", "accepted", "uncommitted_finish")
        writes = []
        started = perf_counter()
        with (
            CaptureQueriesContext(connection) as queries,
            patch(
                "django.utils.timezone.now",
                return_value=timezone.now() + timedelta(seconds=61),
            ),
        ):
            work(lambda job: writes.append(job.pk))
            work(lambda job: writes.append(job.pk))
        job = Delivery.objects.get()
        self.assertEqual(Attempt.objects.count(), 1)
        self.assertEqual(job.state, "unknown" if pending else "accepted")
        self.assertEqual(len(writes), int(point == "uncommitted_claim"))
        effects += len(writes)
        self.assertLessEqual(effects, 1)
        self.assertTrue(effects or pending)
        report = {
            "point": point,
            "db": connection.vendor,
            "effects": effects,
            "state": job.state,
            "duplicates": max(0, effects - 1),
            "missing": int(not effects),
            "false_accept": int(not effects and job.state == "accepted"),
            "holds": int(job.state == "unknown"),
            "child_queries": child["queries"],
            "restart_queries": len(queries),
            "restart_ms": round((perf_counter() - started) * 1000, 2),
        }
        print("CRASH " + json.dumps(report))
        if folder := os.getenv("MAILROOM_REPORTS"):
            (Path(folder) / f"crash-{connection.vendor}-{point}.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )


for point in (
    "uncommitted_claim",
    "claimed",
    "accepted",
    "uncommitted_finish",
    "committed_finish",
    "reconnect",
):
    setattr(Crashes, "test_" + point, lambda self, point=point: self.check(point))

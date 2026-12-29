"""One real maintenance inspection per job, one simulated dispatch destination."""

import json
import os
from collections import Counter
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone
from jobs.models import Event, Job
from jobs.tests import Fixture, command

from mailroom.models import Attempt, Delivery


class Outage(Fixture, TransactionTestCase):
    def test_recovery(self):
        size = int(os.environ.get("MAILROOM_INSPECTIONS", "20"))
        self.assertTrue(10 <= size <= 1000)
        calls = Counter()
        effects = Counter()
        journal = {}
        visible = set()
        queries = 0

        def count(execute, sql, params, many, context):
            nonlocal queries
            queries += 1
            return execute(sql, params, many, context)

        class Provider:
            online = False

            def send(self, job, key):
                calls["writes"] += 1
                # Every attempt gets an explicit provider-side result, even on rejection.
                journal[str(job.lease)] = self.online or calls["writes"] <= 8
                if journal[str(job.lease)]:
                    effects[job.pk] += 1
                if not self.online:
                    raise TimeoutError

            def observed(self, job):
                calls["reads"] += 1
                return self.online and job.pk in visible

        def ops(action, **options):
            stream = StringIO()
            call_command(
                "mailroom_ops", action, tenant="north", stdout=stream, **options
            )
            return [json.loads(line) for line in stream.getvalue().splitlines()]

        def drain():
            call_command("mailroom_work", limit=size, stdout=StringIO())

        registry = {
            ("north", "dispatch"): {
                "adapter": Provider,
                "policy": {"failure_limit": 10, "cooldown": 60},
            }
        }
        with (
            self.settings(
                MAILROOM_DESTINATIONS=registry,
                MAILROOM_ALERTS={"north": {"failures": 10}},
            ),
            connection.execute_wrapper(count),
        ):
            for i in range(size):
                if i:
                    job = Job.objects.create(
                        shop="north",
                        asset=f"Press {i + 7}",
                        tech=self.tech,
                        manager=self.lead,
                    )
                    self.path = (
                        f"/fieldroom/v1/resources/orders/{job.pk}/actions/inspect"
                    )
                self.assertEqual(self.send(command()).status_code, 200)
            self.assertEqual(Event.objects.count(), size)
            self.assertEqual(Delivery.objects.count(), size)
            drain()
            self.assertEqual(calls["writes"], 10)
            with self.assertRaises(CommandError):
                ops("stats", alert=True)
            incident = ops("stats")[0]["accounts"][0]
            self.assertEqual(incident["alerts"], ["failures"])
            self.assertEqual(incident["backlog"], size - 10)
            self.assertEqual(incident["holds"], 10)
            drain()
            self.assertEqual(calls["writes"], 10)
            visible.update(list(effects)[:6])
            Provider.online = True
            start = monotonic()
            results = ops("observe", apply=True)
            remaining = [item for item in results if item["status"] == "held"]
            self.assertEqual(len(remaining), 4)
            # The simulated operator has an independent provider journal.
            rows = [
                {
                    "token": item["token"],
                    "accepted": journal[item["token"]],
                    "reference": f"receipt-{item['id']}",
                }
                for item in remaining
            ]
            with NamedTemporaryFile(mode="w") as evidence:
                json.dump(rows, evidence)
                evidence.flush()
                for apply in (False, True):
                    ops(
                        "resolve",
                        file=evidence.name,
                        actor="lab-operator",
                        justification="Checked dispatch journal",
                        apply=apply,
                    )
                    if not apply:
                        self.assertEqual(
                            Attempt.objects.filter(outcome="unknown").count(), 4
                        )
            self.assertEqual(
                Attempt.objects.filter(resolved_by="lab-operator")
                .values("decision_batch")
                .distinct()
                .count(),
                1,
            )
            false = sum(
                job.pk not in effects
                for job in Delivery.objects.filter(state="accepted")
            )
            # Advance the worker clock without editing queue or account state.
            future = timezone.now() + timedelta(seconds=61)
            with patch("django.utils.timezone.now", return_value=future):
                drain()
                stats = ops("stats", alert=True)[0]
            elapsed = round((monotonic() - start) * 1000)
            false += sum(
                job.pk not in effects
                for job in Delivery.objects.filter(state="accepted")
            )
            duplicates = sum(n - 1 for n in effects.values())
            self.assertEqual((duplicates, false, len(effects)), (0, 0, size))
            self.assertEqual(stats["states"], {"accepted": size})
            self.assertEqual(stats["automatic_resolutions"], 6)
            self.assertEqual(stats["operator_decisions"], 4)
            self.assertEqual(calls, {"writes": size + 2, "reads": 20})
            report = {
                "inspections": size,
                "initial_holds": incident["holds"],
                "queued_during_outage": incident["backlog"],
                "automatic_resolutions": stats["automatic_resolutions"],
                "mean_resolution_ms": stats["mean_resolution_ms"],
                "automatic_percent": 100
                * stats["automatic_resolutions"]
                / incident["holds"],
                "operator_decisions": stats["operator_decisions"],
                "decisions_per_1000": stats["decisions_per_1000"],
                "duplicates": duplicates,
                "false_confirmations": false,
                "drain_ms": elapsed,
                "simulated_clock_advance_seconds": 61,
                "sql_queries": queries,
                "provider_calls": dict(calls),
                "backend": os.environ.get("LAB_BACKEND"),
                "database": connection.vendor,
            }
            print("OUTAGE " + json.dumps(report, sort_keys=True))

            if folder := os.environ.get("MAILROOM_OUTAGE_REPORTS"):
                path = (
                    Path(folder)
                    / f"outage-{connection.vendor}-{os.environ['LAB_BACKEND']}.json"
                )
                path.write_text(json.dumps(report, indent=2) + "\n")

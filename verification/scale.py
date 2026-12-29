"""Full queue drain with the production worker and one maintenance inspection seed."""

import json
import os
from collections import Counter
from pathlib import Path
from time import perf_counter

from django.db import connection
from django.test import TransactionTestCase
from jobs.tests import Fixture, command

from mailroom.models import Attempt, Delivery
from mailroom.worker import work


def footprint():
    with connection.cursor() as cursor:
        if connection.vendor == "sqlite":
            cursor.execute("PRAGMA page_count")
            pages = cursor.fetchone()[0]
            cursor.execute("PRAGMA page_size")
            return pages * cursor.fetchone()[0]
        cursor.execute("SELECT pg_database_size(current_database())")
        return cursor.fetchone()[0]


class Scale(Fixture, TransactionTestCase):
    def test_native_batch(self):
        self._drain(batch=True)

    def test_drain(self):
        self._drain(batch=False)

    def _drain(self, *, batch):
        from mailroom.batch import work_batch
        from mailroom.capabilities import Capabilities

        size = int(os.getenv("MAILROOM_SCALE", "100"))
        self.assertTrue(1 <= size <= 100000)
        self.accepted(command())
        seed = Delivery.objects.get()
        base = footprint()
        for start in range(1, size, 500):
            Delivery.objects.bulk_create(
                [
                    Delivery(
                        plan_id=seed.plan_id,
                        rule=seed.rule,
                        account=seed.account,
                        operation=seed.operation,
                        target=f"fixture-{i}",
                        payload=seed.payload,
                    )
                    for i in range(start, min(size, start + 500))
                ]
            )
        queued = footprint()
        seen = set()
        queries = 0
        profile = Counter()

        def count(execute, sql, params, many, context):
            nonlocal queries
            queries += 1
            profile[sql.split()[0].upper()] += 1
            return execute(sql, params, many, context)

        class Sink:
            capabilities = Capabilities(batch_size=10, retry_owner="mailroom")

            def send_batch(self, messages):
                seen.update(m.idempotency_key for m in messages)
                return [None] * len(messages)

            def send(self, job, key):
                seen.add(key)

        started = perf_counter()
        with (
            connection.execute_wrapper(count),
            self.settings(
                MAILROOM_DESTINATIONS={("north", "dispatch"): {"adapter": Sink}}
            ),
        ):
            if batch:
                result = Counter()
                for _ in range((size + 9) // 10):
                    result.update(work_batch("north", "dispatch"))
            else:
                result = work(limit=size + 1)
        elapsed = perf_counter() - started
        self.assertEqual(result, {"expired": 0, "accepted": size})
        self.assertEqual(len(seen), size)
        self.assertEqual(Attempt.objects.count(), size)
        self.assertEqual(Delivery.objects.filter(state="accepted").count(), size)
        report = {
            "database": connection.vendor,
            "deliveries": size,
            "seconds": round(elapsed, 3),
            "per_second": round(size / elapsed, 2),
            "queries": queries,
            "sql_by_statement": dict(profile),
            "queries_per_delivery": round(queries / size, 3),
            "base_bytes": base,
            "queued_bytes": queued,
            "final_bytes": footprint(),
        }
        print(("BATCH " if batch else "SCALE ") + json.dumps(report), flush=True)
        if folder := os.getenv("MAILROOM_REPORTS"):
            (
                Path(folder)
                / f"{'batch' if batch else 'scale'}-{connection.vendor}-{size}.json"
            ).write_text(json.dumps(report, indent=2) + "\n")


class Fairness(Fixture, TransactionTestCase):
    def test_quiet_tenant(self):
        from mailroom.planner import Route, enqueue

        self.accepted(command())
        route = Route("v1", "dispatch", "notify", "fixture", {})
        for tenant, n in [("north", 99), ("south", 1)]:
            for i in range(n):
                enqueue(
                    tenant=tenant,
                    source="queue",
                    event_id=str(i),
                    event={},
                    routes=lambda: [route],
                )
        seen = []
        # Separate one-item batches exercise cursor recovery between workers.
        for _ in range(2):
            work(lambda job: seen.append(job.plan.tenant), limit=1, fair=True)
        self.assertEqual(seen, ["north", "south"])
        self.assertEqual(Delivery.objects.filter(state="ready").count(), 99)

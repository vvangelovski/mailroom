"""Matched wake-ups and repeated multi-account drains. No network."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from pathlib import Path
from threading import Barrier, Lock
from time import perf_counter

from django.db import connection
from django.test import TransactionTestCase

from mailroom.api import work
from mailroom.models import Attempt, Delivery, Plan, Window


def report(name, values):
    values["database"] = connection.vendor
    print(name, json.dumps(values), flush=True)
    if folder := os.getenv("MAILROOM_REPORTS"):
        (Path(folder) / f"{name}-{connection.vendor}.json").write_text(
            json.dumps(values, indent=2) + "\n"
        )


def percentiles(times):
    return {
        f"p{p}_ms": round(sorted(times)[ceil(len(times) * p / 100) - 1] * 1000, 3)
        for p in (50, 95, 99)
    }


class Throughput(TransactionTestCase):
    def test_wakeup(self):
        seen = set()

        class Sink:
            def send(self, job, key):
                seen.add(key)

        plan = Plan.objects.create(tenant="north", source="test", event_id="1")
        sql = 0

        def count(execute, statement, params, many, context):
            nonlocal sql
            sql += 1
            return execute(statement, params, many, context)

        timings = {"scan": [], "targeted": []}
        queries = {"scan": 0, "targeted": 0}
        with self.settings(
            MAILROOM_DESTINATIONS={("north", "dispatch"): {"adapter": Sink}}
        ):
            Window.objects.create(tenant="north", account="dispatch")
            for i in range(200):
                mode = ("scan", "targeted", "targeted", "scan")[i % 4]
                job = Delivery.objects.create(
                    plan=plan,
                    rule="v1",
                    account="dispatch",
                    operation="notify",
                    target=str(i),
                    payload={},
                )
                options = (
                    {"tenant": "north", "delivery_id": job.pk}
                    if mode == "targeted"
                    else {}
                )
                sql = 0
                with connection.execute_wrapper(count):
                    start = perf_counter()
                    result = work(limit=1, **options)
                    timings[mode].append(perf_counter() - start)
                queries[mode] += sql
                self.assertEqual(result["accepted"], 1)
        self.assertEqual(len(seen), 200)
        self.assertLess(queries["targeted"], queries["scan"])
        report(
            "wakeup",
            {
                mode: {
                    "queries": queries[mode],
                    "count": len(times),
                    **percentiles(times),
                }
                for mode, times in timings.items()
            },
        )

    def test_sustained(self):
        workers = 4 if connection.vendor == "postgresql" else 1
        rounds = 4
        size = 500
        plans = [
            Plan.objects.create(tenant=f"t{i}", source="test", event_id="1")
            for i in range(8)
        ]
        seen = set()
        lock = Lock()
        active = set()
        conflicts = []

        class Sink:
            def send(self, job, key):
                tenant = job.plan.tenant
                with lock:
                    if tenant in active:
                        conflicts.append(tenant)
                    active.add(tenant)
                try:
                    with lock:
                        seen.add(key)
                finally:
                    with lock:
                        active.discard(tenant)

        def drain():
            try:
                connection.ensure_connection()
                gate.wait(timeout=30)
                return work(limit=size + 1).get("accepted", 0)
            finally:
                if workers > 1:
                    connection.close()

        rows = []
        with self.settings(
            MAILROOM_DESTINATIONS={
                (p.tenant, "dispatch"): {"adapter": Sink} for p in plans
            }
        ):
            for n in range(rounds):
                Delivery.objects.bulk_create(
                    [
                        Delivery(
                            plan=plans[i % 8],
                            account="dispatch",
                            rule="r",
                            operation="notify",
                            payload={},
                            target=str(n * size + i),
                        )
                        for i in range(size)
                    ]
                )
                gate = Barrier(workers)
                start = perf_counter()
                if workers == 1:
                    counts = [drain()]
                else:
                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        futures = [pool.submit(drain) for _ in range(workers)]
                        counts = [f.result(timeout=120) for f in futures]
                elapsed = perf_counter() - start
                self.assertEqual(sum(counts), size)
                self.assertEqual(len(seen), (n + 1) * size)
                self.assertFalse(Window.objects.exclude(owner=None).exists())
                rows.append(
                    {"per_worker": counts, "per_second": round(size / elapsed, 2)}
                )
        self.assertEqual(conflicts, [])
        self.assertEqual(
            Attempt.objects.filter(outcome="accepted").count(), size * rounds
        )
        self.assertEqual(
            Delivery.objects.filter(state="accepted").count(), size * rounds
        )
        report("sustained", {"rounds": rows, "workers": workers, "effects": len(seen)})

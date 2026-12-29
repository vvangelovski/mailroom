"""Measure queue wait including a fixed receiver delay under mixed tenant load."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from pathlib import Path
from threading import Barrier, Lock
from time import perf_counter, sleep

from django.db import connection
from django.test import TransactionTestCase

from mailroom.api import Route, enqueue, work
from mailroom.models import Attempt, Delivery


class Contention(TransactionTestCase):
    def measure(self, fair):
        for tenant, size in (("busy", 90), ("quiet", 10)):
            for i in range(size):
                enqueue(
                    tenant=tenant,
                    source="contention",
                    event_id=str(i),
                    event={},
                    routes=lambda: [Route("v1", "dispatch", "notify", "team", {})],
                )
        workers = 4 if connection.vendor == "postgresql" else 1
        gate = Barrier(workers, timeout=15)
        lock = Lock()
        waits = {"busy": [], "quiet": []}
        seen = []

        def send(job):
            arrival = (perf_counter() - start) * 1000
            with lock:
                waits[job.plan.tenant].append(arrival)
                seen.append(job.pk)
            sleep(0.003)

        def drain():
            sql = 0

            def count(execute, statement, params, many, context):
                nonlocal sql
                sql += 1
                return execute(statement, params, many, context)

            try:
                connection.ensure_connection()
                gate.wait()
                with connection.execute_wrapper(count):
                    result = work(send, limit=101, fair=fair)
                return [result.get("accepted", 0), sql]
            finally:
                if workers > 1:
                    connection.close()

        start = perf_counter()
        if workers == 1:
            rows = [drain()]
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(drain) for _ in range(workers)]
                rows = [f.result(timeout=60) for f in futures]
        duration = perf_counter() - start
        self.assertEqual(len(seen), 100)
        self.assertEqual(len(set(seen)), 100)
        self.assertEqual(sum(x[0] for x in rows), 100)
        self.assertEqual(Attempt.objects.count(), 100)
        self.assertEqual(Delivery.objects.filter(state="accepted").count(), 100)
        label = "fair" if fair else "fifo"
        report = {
            "database": connection.vendor,
            "policy": label,
            "per_worker": [x[0] for x in rows],
            "sql": sum(x[1] for x in rows),
            "per_second": round(100 / duration, 2),
            "waits_ms": {
                tenant: {
                    f"p{p}": round(sorted(values)[ceil(p * len(values) / 100) - 1], 2)
                    for p in (50, 95)
                }
                for tenant, values in waits.items()
            },
        }
        print("CONTENTION " + json.dumps(report))
        if folder := os.getenv("MAILROOM_REPORTS"):
            (Path(folder) / f"contention-{connection.vendor}-{label}.json").write_text(
                json.dumps(report, indent=2) + "\n"
            )

    def test_fifo(self):
        self.measure(False)

    def test_fair(self):
        self.measure(True)

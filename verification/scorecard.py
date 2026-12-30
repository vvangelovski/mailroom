"""Summarize complete, matched evaluation directories without optional imports."""

import argparse
import json
from pathlib import Path
from statistics import median


def summarize(folders, database, procurement):
    def load(folder, name):
        return json.loads((folder / f"{name}.json").read_text())

    output = {"database": database, "repetitions": len(folders), "strategies": []}
    for workload in ("maintenance", procurement):
        groups = [
            load(folder, f"comparison-{workload}-{database}") for folder in folders
        ]
        signatures = []
        for rows in groups:
            for row in rows:
                api = row.get("task_api", "django_tasks")
                if (
                    api not in ("django_tasks", "django.tasks")
                    or output.setdefault("task_api", api) != api
                ):
                    raise ValueError("Mixed task backends")
            cells = {(r["strategy"], r["fault"], r["deduplicate"]) for r in rows}
            expected = {
                (strategy, fault, dedup)
                for strategy in ("callback", "outbox", "celery", "tasks", "mailroom")
                for fault in (
                    "ok",
                    "throttle",
                    "lost_reply",
                    "crash",
                    "delayed",
                    "superseded",
                    "no_write",
                )
                for dedup in (True, False)
            }
            if (
                cells != expected
                or len(rows) != len(expected)
                or any(r["workload"] != workload for r in rows)
            ):
                raise ValueError("Incomplete or mismatched comparison")
            signatures.append(
                sorted(
                    (
                        r["strategy"],
                        r["fault"],
                        r["deduplicate"],
                        r["state"],
                        r["effects"],
                        r["writes"],
                        r["reads"],
                    )
                    for r in rows
                )
            )
        if any(signature != signatures[0] for signature in signatures):
            raise ValueError("Cell outcomes vary. Inspect each run.")
        for dedup in (False, True):
            for strategy in ("callback", "outbox", "celery", "tasks", "mailroom"):
                runs = [
                    [
                        r
                        for r in group
                        if r["deduplicate"] == dedup and r["strategy"] == strategy
                    ]
                    for group in groups
                ]
                totals = [
                    {
                        k: sum(row[k] for row in run)
                        for k in (
                            "duplicates",
                            "missing",
                            "false_accept",
                            "unacknowledged",
                            "writes",
                            "reads",
                        )
                    }
                    for run in runs
                ]
                if any(t != totals[0] for t in totals):
                    raise ValueError("Outcomes vary. Review the individual reports.")
                output["strategies"].append(
                    {
                        "workload": workload,
                        "dedup": dedup,
                        "strategy": strategy,
                        **totals[0],
                        "median_sql": median(
                            sum(r["queries"] for r in run) for run in runs
                        ),
                        "median_case_ms": round(
                            median(r["ms"] for run in runs for r in run), 2
                        ),
                    }
                )
    for policy in ("fair", "fifo"):
        rows = [load(folder, f"contention-{database}-{policy}") for folder in folders]
        output[policy] = {
            f"{tenant}_{p}_ms": median(row["waits_ms"][tenant][p] for row in rows)
            for tenant in ("busy", "quiet")
            for p in ("p50", "p95")
        }
        output[policy]["per_second"] = median(row["per_second"] for row in rows)
    if any(
        path for folder in folders for path in folder.glob(f"batch-{database}-*.json")
    ):
        for mode in ("scale", "batch"):
            drains = []
            for folder in folders:
                (path,) = folder.glob(f"{mode}-{database}-*.json")
                drains.append(load(folder, path.stem))
            if len({r["deliveries"] for r in drains}) != 1:
                raise ValueError("Mismatched drain sizes")
            output[mode] = {
                key: median(row[key] for row in drains)
                for key in (
                    "deliveries",
                    "queries",
                    "per_second",
                    "queries_per_delivery",
                )
            }
        if output["scale"]["deliveries"] != output["batch"]["deliveries"]:
            raise ValueError("Compare equal drain sizes")
    if any((folder / f"wakeup-{database}.json").exists() for folder in folders):
        wakeups = [load(folder, f"wakeup-{database}") for folder in folders]
        sustained = [load(folder, f"sustained-{database}") for folder in folders]
        drills = [load(folder, f"rehearsal-{database}") for folder in folders]
        for wake, drain, drill in zip(wakeups, sustained, drills, strict=True):
            if any(record["database"] != database for record in (wake, drain, drill)):
                raise ValueError("Mismatched database")
            if wake["scan"]["count"] != 100 or wake["targeted"]["count"] != 100:
                raise ValueError("Incomplete wake-up benchmark")
            if (
                drain["workers"] != (4 if database == "postgresql" else 1)
                or len(drain["rounds"]) != 4
                or drain["effects"] != 2000
                or any(
                    len(r["per_worker"]) != drain["workers"]
                    or sum(r["per_worker"]) != 500
                    for r in drain["rounds"]
                )
            ):
                raise ValueError("Incomplete drain")
            if (
                drill["ready_for_review"]
                or drill["intended"] != 1000
                or drill["holds"] != 1
                or drill["unverified"] != 1
                or drill["decisions"] != 2
                or drill["duplicates"]
                or drill["false_acceptances"]
                or "simulation" not in drill["blockers"]
            ):
                raise ValueError("Unsafe rehearsal result")
        output["wakeup"] = {
            mode: {
                key: median(r[mode][key] for r in wakeups)
                for key in ("count", "queries", "p50_ms", "p95_ms", "p99_ms")
            }
            for mode in ("scan", "targeted")
        }
        output["sustained"] = {
            "workers": sustained[0]["workers"],
            "median_per_second": round(
                median(row["per_second"] for r in sustained for row in r["rounds"]), 2
            ),
        }
        output["rehearsal"] = drills
    planning = [load(folder, f"planning-{database}") for folder in folders]
    for profile in planning:
        if (
            profile["database"] != database
            or profile["bulk"]["queries"] > 20
            or profile["single"]["queries"] > 600
        ):
            raise ValueError("Planning budget failed")
    output["planning"] = {
        mode: {key: median(p[mode][key] for p in planning) for key in ("queries", "ms")}
        for mode in ("single", "bulk")
    }
    output["restore"] = [load(folder, f"restore-{database}") for folder in folders]
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folders", type=Path, nargs="+")
    parser.add_argument(
        "--database", choices=["sqlite", "postgresql"], default="sqlite"
    )
    parser.add_argument(
        "--procurement", choices=["procurement", "flowroom"], default="procurement"
    )
    args = parser.parse_args()
    if len({path.resolve() for path in args.folders}) != len(args.folders):
        parser.error("Supply each run once")
    print(
        json.dumps(summarize(args.folders, args.database, args.procurement), indent=2)
    )

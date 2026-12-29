"""Counts are for deliberately injected cases, never production estimates."""

from math import ceil
from statistics import median


def summarize(cases):
    rows = [row for case in cases for row in case["deliveries"]]
    times = sorted(
        row["resolution_ms"] for row in rows if row["resolution_ms"] is not None
    )
    holds = sum(row["final"] == "unknown" for row in rows)
    return {
        "deliveries": len(rows),
        "duplicates": sum(max(0, row["effects"] - 1) for row in rows),
        "false_acceptances": sum(
            row["final"] == "accepted" and not row["effects"] for row in rows
        ),
        "unacknowledged_effects": sum(
            row["effects"] > 0 and row["final"] != "accepted" for row in rows
        ),
        "initial_unknown": sum(row["first"] == "unknown" for row in rows),
        "confirmed_by_sweep_or_feedback": len(times),
        "holds": holds,
        "holds_per_1000": round(1000 * holds / len(rows), 2) if rows else None,
        "median_resolution_ms": median(times) if times else None,
        "p95_resolution_ms": times[ceil(0.95 * len(times)) - 1] if times else None,
        "sql_queries": sum(case["queries"] for case in cases),
        "provider_operations": sum(sum(case["requests"].values()) for case in cases),
    }

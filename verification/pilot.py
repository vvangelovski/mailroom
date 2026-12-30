"""Offline reconciliation of a predeclared pilot cohort. No provider calls."""

import argparse
import json
from collections import Counter
from pathlib import Path


def number(value):
    if type(value) is not int or value < 0:
        raise ValueError("Expected a nonnegative whole number")
    return value


def assess(manifest, records, *, budget_seconds, max_age_seconds, simulation=True):
    number(budget_seconds)
    number(max_age_seconds)
    if (
        not isinstance(manifest, list)
        or not manifest
        or any(not isinstance(k, str) or not k.strip() for k in manifest)
        or len(set(manifest)) != len(manifest)
    ):
        raise ValueError("Expected distinct intended delivery IDs")
    expected = set(manifest)
    totals = Counter()
    oldest = 0
    fields = {
        "id",
        "state",
        "effects",
        "decisions",
        "review_seconds",
        "hold_seconds",
        "scope_verified",
    }
    if not isinstance(records, list):
        raise TypeError("Expected a list of records")
    for row in records:
        if not isinstance(row, dict) or set(row) != fields or row["id"] not in expected:
            raise ValueError("Unexpected, incomplete or repeated evidence")
        expected.remove(row["id"])
        state = row["state"]
        effects = row["effects"]
        if (
            state not in ("accepted", "unknown", "failed", "missing")
            or type(row["scope_verified"]) is not bool
        ):
            raise ValueError("Invalid state or scope")
        totals["scope_errors"] += int(not row["scope_verified"])
        totals["decisions"] += number(row["decisions"])
        totals["review_seconds"] += number(row["review_seconds"])
        age = number(row["hold_seconds"])
        oldest = max(age, oldest)
        if state != "unknown" and age:
            raise ValueError("Only a hold has a current age")
        totals["holds"] += int(state == "unknown")
        totals["unaccepted"] += int(state != "accepted")
        if effects is None:
            totals["unverified"] += 1
        else:
            totals["duplicates"] += max(number(effects) - 1, 0)
            totals["missing"] += int(effects == 0)
            totals["false_acceptances"] += int(state == "accepted" and effects == 0)
    if expected:
        raise ValueError("Missing cohort records")
    reasons = [
        key
        for key in (
            "scope_errors",
            "duplicates",
            "missing",
            "false_acceptances",
            "unverified",
            "unaccepted",
        )
        if totals[key]
    ]
    if oldest > max_age_seconds:
        reasons.append("hold_age")
    if totals["review_seconds"] > budget_seconds:
        reasons.append("review_budget")
    if len(manifest) < 1000:
        reasons.append("sample_size")
    if simulation:
        reasons.append("simulation")
    return {
        "intended": len(manifest),
        "oldest_hold_seconds": oldest,
        "decisions_per_1000": round(totals["decisions"] * 1000 / len(manifest), 2),
        **{
            k: totals[k]
            for k in (
                "decisions",
                "review_seconds",
                "duplicates",
                "missing",
                "unverified",
                "holds",
                "unaccepted",
                "false_acceptances",
                "scope_errors",
            )
        },
        "blockers": reasons,
        "ready_for_review": not reasons,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("records", type=Path)
    parser.add_argument("--budget-seconds", type=int, required=True)
    parser.add_argument("--max-age-seconds", type=int, required=True)
    parser.add_argument("--live-evidence", action="store_true")
    args = parser.parse_args()
    result = assess(
        json.loads(args.manifest.read_text()),
        json.loads(args.records.read_text()),
        budget_seconds=args.budget_seconds,
        max_age_seconds=args.max_age_seconds,
        simulation=not args.live_evidence,
    )
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["ready_for_review"] else 1)

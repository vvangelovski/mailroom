"""Run only in a fresh interpreter with our disposable SQLite database."""

import argparse
import json
import os
from pathlib import Path

from .report import summarize


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sandbox", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.sandbox and os.environ.get("VERIFY_MODE") != "sandbox":
        parser.error("Sandbox calls also require VERIFY_MODE=sandbox")
    os.environ["DJANGO_SETTINGS_MODULE"] = "verification.settings"
    import django

    django.setup()
    from django.core.management import call_command
    from django.db import connection

    from .providers import PropertyCheckError, Sandbox
    from .scenarios import CASES, SMOKE, run

    if connection.vendor != "sqlite" or connection.settings_dict["NAME"] != ":memory:":
        parser.error("Disposable database required")
    call_command("migrate", verbosity=0)
    cases = []
    report = {
        "schema": 1,
        "mode": "sandbox" if args.sandbox else "simulation",
        "cases": cases,
    }
    stage = "account_checks"
    sandbox = None
    try:
        if args.sandbox:
            report["read_timeouts"] = []
            sandbox = Sandbox(timeouts=report["read_timeouts"])
        if sandbox:
            report["mr_external_id_unique"] = True
        for stage in SMOKE if sandbox else CASES:
            call_command("flush", verbosity=0, interactive=False)
            cases.append(run(stage, sandbox=sandbox))
        report["passed"] = True
    except Exception as exc:
        # Never serialize exception text, URLs, Django settings or provider bodies.
        report.update(passed=False, failed_stage=stage, error_type=type(exc).__name__)
        if isinstance(exc, PropertyCheckError):
            report["error"] = str(exc)
        if sandbox:
            report["failure_evidence"] = getattr(sandbox, "last_evidence", None)
        if not args.sandbox:
            raise
    finally:
        if sandbox:
            report["network_requests"] = 48 - sandbox.remaining
        report["summary"] = summarize(cases)
        raw = json.dumps(report, indent=2, sort_keys=True)
        if args.report:
            args.report.write_text(raw + "\n", encoding="utf-8")
        print(raw)
    return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())

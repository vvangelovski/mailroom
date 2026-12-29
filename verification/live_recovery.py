"""Explicit test label only. Never imported by ordinary lab discovery."""

import json
import os
import secrets
from pathlib import Path

import requests
from django.test import override_settings

from .maintenance import InspectionProcess
from .recovery import Recovery


class LiveRecovery(InspectionProcess):
    def test_postmark(self):
        if os.environ.get("VERIFY_MODE") != "sandbox-recovery":
            self.fail("Expected explicit sandbox-recovery mode")
        report = {"passed": False, "failed_stage": "configuration"}
        experiment = None
        try:
            with (
                requests.Session() as session,
                override_settings(SECRET_KEY=secrets.token_hex(32)),
            ):
                experiment = Recovery(os.environ, session)
                mode = os.getenv("VERIFY_PREFLIGHT_ONLY", "false")
                if mode == "true":
                    experiment.check_relay()
                elif mode == "false":
                    experiment.run(self)
                else:
                    raise ValueError("Unexpected preflight flag")
        except Exception:  # noqa: BLE001 - keep provider exceptions out of CI logs
            if experiment:
                report = {**experiment.report, "failed_stage": experiment.stage}
        else:
            report = experiment.report
        Path(os.environ["VERIFY_REPORT"]).write_text(
            json.dumps(report, indent=2) + "\n"
        )
        print(json.dumps(report))
        self.assertTrue(report["passed"], "See sanitized recovery report")

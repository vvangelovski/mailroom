"""Explicit integration with the sibling Mailroom verification checkout."""

from unittest.mock import patch

from django.test import TransactionTestCase
from jobs.models import Event
from jobs.tests import Fixture, command

from mailroom.api import enqueue
from verification.scenarios import CASES, run
from verification.scenarios import routes as inspection_routes


class Inspections(Fixture, TransactionTestCase):
    def submit(self, world):
        def fanout(*, routes, **kwargs):
            payload = routes()[0].payload
            self.assertEqual(payload["action"], "inspect")
            self.assertEqual(payload["job"], self.job.pk)
            return enqueue(
                **kwargs, routes=lambda: inspection_routes(world, payload["event"])
            )

        with patch("jobs.rooms.enqueue", fanout):
            self.accepted(command())
        self.assertEqual(Event.objects.get().job_id, self.job.pk)

    def verify(self, case):
        report = run(case, self.submit)
        self.assertEqual(len(report["deliveries"]), 3)


for case in CASES:
    setattr(Inspections, "test_" + case, lambda self, name=case: self.verify(name))

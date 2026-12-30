from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest import skipUnless

from django.db import IntegrityError, connection, connections
from django.test import TransactionTestCase
from django.utils import timezone
from ledgerroom import Event
from ledgerroom.django.models import DestinationPause, Pending
from ledgerroom.django.store import DjangoStore

from .comparison import Throttled, accept, direct, dispatch
from .models import Delivery, Plan

EVENT = Event("north", "member:9", 1, "update-1", "member.updated", "{}")


class Destinations:
    def __init__(self):
        self.calls = Counter()
        self.contacts = {}

    def send(self, destination, data):
        self.calls[destination] += 1
        if destination == "crm":
            if self.calls[destination] == 1:
                raise Throttled()
            self.contacts[data["tenant"], data["stream"]] = data["revision"]
            if self.calls[destination] == 2:
                raise TimeoutError("lost reply after applying update")
        if destination == "webhook" and self.calls[destination] == 1:
            raise TimeoutError("unknown outcome")


class Comparison(TransactionTestCase):
    def setUp(self):
        self.store = DjangoStore()
        self.store.append(EVENT)
        self.remote = Destinations()

    def step(self, callback, result):
        # Advance the retry clock on the one disposable queue.
        Pending.objects.update(available_at=None)
        DestinationPause.objects.update(until=timezone.now())
        stats = self.store.work(send=callback, limit=1)
        self.assertEqual(stats[result], 1, (stats, self.remote.calls))

    def test_direct_repeats_successful_calls(self):
        for result in ["retried", "paused", "paused", "delivered"]:
            self.step(lambda event: direct(event, self.remote.send), result)
        self.assertEqual(self.remote.calls, {"email": 4, "crm": 4, "webhook": 2})

    def test_planner_isolates_retries_and_holds_unknown_outcomes(self):
        def lost_ack(event):
            accept(event)
            raise RuntimeError("lost acknowledgment")

        self.step(lost_ack, "retried")
        dispatch(self.remote.send)
        self.step(accept, "delivered")
        dispatch(self.remote.send)
        dispatch(self.remote.send)
        self.assertEqual(self.remote.calls, {"email": 1, "crm": 2, "webhook": 1})
        self.assertEqual(self.remote.contacts, {("north", "member:9"): 1})
        self.assertEqual(
            dict(Delivery.objects.values_list("destination", "state")),
            {"email": "accepted", "crm": "unknown", "webhook": "unknown"},
        )

    def test_empty_decision_and_tenant_isolation(self):
        accept(EVENT, ())
        accept(EVENT)
        accept(replace(EVENT, tenant="south"))
        self.assertEqual(Plan.objects.count(), 2)
        self.assertEqual(Delivery.objects.filter(plan__tenant="north").count(), 0)
        self.assertEqual(Delivery.objects.filter(plan__tenant="south").count(), 3)
        with self.assertRaises(ValueError):
            accept(replace(EVENT, body='{"changed":true}'))

    def test_invalid_plan_rolls_back(self):
        with self.assertRaises(IntegrityError):
            accept(EVENT, ("email", "email"))
        self.assertFalse(Plan.objects.exists())
        self.assertFalse(Delivery.objects.exists())

    @skipUnless(connection.vendor == "postgresql", "requires PostgreSQL")
    def test_concurrent_acceptance(self):
        def submit(_):
            try:
                accept(EVENT)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(submit, range(32)))
        self.assertEqual(Plan.objects.count(), 1)
        self.assertEqual(Delivery.objects.count(), 3)

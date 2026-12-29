"""Three offline provider patterns using the maintenance command's delivery."""

from django.test import TransactionTestCase
from jobs.tests import Fixture, command

from mailroom.conformance import verify_provider
from mailroom.models import Delivery
from mailroom.sdk import Receipt, Rejected, Retryable


class Submit:
    def __init__(self, case):
        self.case = case
        self.identity = None
        self.reads = 0

    def deliver(self, message):
        self.identity = message.idempotency_key
        message.payload.clear()
        if self.case == "rejected":
            raise Rejected()
        if self.case == "throttled":
            raise Retryable(after=30)
        if self.case != "accepted":
            raise TimeoutError


class Probe(Submit):
    def observed(self, message):
        return self.case == "confirmed" and message.idempotency_key == self.identity


class Lookup(Submit):
    def lookup_receipt(self, message):
        self.reads += 1
        if self.case == "lost" or (self.case == "delayed" and self.reads == 1):
            return None
        return Receipt(
            "another" if self.case == "mismatched" else self.identity,
            "provider-receipt",
        )


class Contracts(Fixture, TransactionTestCase):
    def test_patterns(self):
        self.accepted(command())
        job = Delivery.objects.select_related("plan").get()
        for capability, provider in (
            ("send", Submit),
            ("observed", Probe),
            ("receipt", Lookup),
        ):
            with self.subTest(capability=capability):
                result = verify_provider(provider, job, capability=capability)
                self.assertEqual(result["lost"], "held")
        self.assertTrue(job.payload)
        self.assertFalse(job.attempt_set.exists())

    def test_broken_provider(self):
        self.accepted(command())

        class Broken(Lookup):
            def lookup_receipt(self, message):
                if self.case == "lost":
                    return Receipt(self.identity, "invented")
                return super().lookup_receipt(message)

        with self.assertRaisesRegex(AssertionError, "lost"):
            verify_provider(Broken, Delivery.objects.get())

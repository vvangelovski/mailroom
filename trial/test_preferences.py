from dataclasses import replace
from unittest.mock import Mock

from django.db import transaction
from django.test import TransactionTestCase
from django.utils import timezone

from mailroom.models import Attempt, Delivery, PolicyChange, PolicyEntry
from mailroom.planner import Notification, Route, enqueue
from mailroom.preferences import set_preference, set_suppression, suppression_reason
from mailroom.worker import Retryable, reconcile, work

EMAIL = Notification(
    "receipt-v1",
    "smtp",
    "send",
    "member:1",
    {"id": 42},
    channel="email",
    topic="receipts",
)
SCOPE = {"tenant": "north", "target": "member:1", "channel": "email"}
AUDIT = {"actor": "member:1", "reference": "settings-1"}


def prefer(enabled):
    return set_preference(**SCOPE, topic="receipts", enabled=enabled, **AUDIT)


def block(reason, blocked=True):
    return set_suppression(**SCOPE, reason=reason, blocked=blocked, **AUDIT)


def plan(identity="one", *routes, tenant="north"):
    return enqueue(
        tenant=tenant,
        source="shop",
        event_id=identity,
        event={"id": 42},
        routes=lambda: routes or [EMAIL],
    )


class Preferences(TransactionTestCase):
    def test_suppression_is_final_and_minimal(self):
        original = plan()
        job = original.deliveries.get()
        self.assertEqual(
            (job.state, job.suppression, job.payload), ("suppressed", "no_opt_in", {})
        )
        prefer(True)
        self.assertEqual(plan(), original)
        send = Mock()
        work(send)
        send.assert_not_called()
        self.assertFalse(Attempt.objects.exists())
        plan("two")
        self.assertEqual(work(send)["accepted"], 1)

    def test_only_selected_channel_target_topic_and_tenant(self):
        prefer(False)
        default = replace(EMAIL, default_enabled=True)
        plan(
            "one",
            default,
            replace(default, account="push", channel="push"),
            replace(default, target="member:2"),
            replace(default, rule="other", topic="alerts"),
        )
        plan("one", default, tenant="south")
        self.assertEqual(work(Mock())["accepted"], 4)
        self.assertEqual(
            Delivery.objects.get(state="suppressed").suppression, "opted_out"
        )

    def test_independent_blocks_override_opt_in(self):
        prefer(True)
        block("bounce")
        block("operator")
        block("bounce", False)
        self.assertEqual(suppression_reason(**SCOPE, topic="receipts"), "channel_block")
        block("operator", False)
        self.assertEqual(suppression_reason(**SCOPE, topic="receipts"), "")

    def test_late_opt_out_does_not_prevent_crm_or_webhook(self):
        prefer(True)
        plan(
            "one",
            EMAIL,
            Route("v1", "crm", "upsert", "member:1", {}),
            Route("v1", "hook", "notify", "member:1", {}),
        )
        prefer(False)
        sent = []
        result = work(lambda job: sent.append(job.account))
        self.assertEqual(result["suppressed"], 1)
        self.assertEqual(sent, ["crm", "hook"])
        self.assertEqual(Delivery.objects.get(account="smtp").attempts, 0)
        self.assertEqual(Attempt.objects.count(), 2)

    def test_registered_retry_rechecks_and_preserves_first_attempt(self):
        prefer(True)
        plan()

        class Busy:
            def send(self, job, key):
                raise Retryable()

        with self.settings(
            MAILROOM_DESTINATIONS={("north", "smtp"): {"adapter": Busy}}
        ):
            self.assertEqual(work()["retry"], 1)
            block("bounce")
            Delivery.objects.update(due=timezone.now())
            self.assertEqual(work()["suppressed"], 1)
        job = Delivery.objects.get()
        self.assertEqual(
            (job.attempts, job.suppression, job.payload), (1, "channel_block", {})
        )
        self.assertEqual(Attempt.objects.get().outcome, "retry")

    def test_unknown_stays_unknown_until_verified(self):
        prefer(True)
        plan()
        work(Mock(side_effect=TimeoutError()))
        prefer(False)
        self.assertEqual(work(Mock()), {"expired": 0})
        reconcile(
            tenant="north",
            token=Attempt.objects.get().token,
            accepted=False,
            reference="ticket",
        )
        self.assertEqual(work(Mock())["suppressed"], 1)

    def test_history_is_atomic_and_repeat_is_noop(self):
        prefer(True)
        prefer(True)
        with transaction.atomic():
            prefer(False)
            transaction.set_rollback(True)
        self.assertTrue(PolicyEntry.objects.get().active)
        change = PolicyChange.objects.get()
        self.assertEqual((change.actor, change.reference), ("member:1", "settings-1"))
        prefer(False)
        self.assertEqual(
            list(PolicyChange.objects.order_by("pk").values_list("active", flat=True)),
            [True, False],
        )

    def test_invalid_rules_roll_back(self):
        for route in [
            replace(EMAIL, channel=""),
            replace(EMAIL, topic=" "),
            replace(EMAIL, default_enabled="yes"),
        ]:
            with self.assertRaises(ValueError):
                plan("one", route)
        self.assertFalse(Delivery.objects.exists())
        with self.assertRaises(ValueError):
            prefer("false")

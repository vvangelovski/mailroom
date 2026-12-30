from django.contrib.auth import get_user_model
from django.test import Client, TransactionTestCase
from django.urls import reverse

from mailroom.inbox import Inbox
from mailroom.models import InboxEntry
from mailroom.planner import Notification, enqueue
from mailroom.preferences import set_preference
from mailroom.worker import work


def notify(title, tenant="north", target="ada", identity="1"):
    return enqueue(
        tenant=tenant,
        source="bookings",
        event_id=identity,
        event={"id": identity},
        routes=lambda: [
            Notification(
                "v1",
                "inbox",
                "notify",
                target,
                {
                    "title": title,
                    "body": "<script>bad()</script>",
                    "secret": "private-value",
                },
                channel="inbox",
                topic="bookings",
                default_enabled=True,
            )
        ],
    )


class InboxChecks(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("ada")
        self.client.force_login(self.user)
        notify("Reservation")
        notify("Foreign tenant", "south")
        notify("Other member", target="ben", identity="2")
        work()
        self.item = InboxEntry.objects.get(tenant="north", target="ada")

    def url(self, action, pk=None):
        return reverse("mailroom:update", args=[pk or self.item.pk, action])

    def test_private_and_live(self):
        for params in ({}, {"fragment": "1", "target": "ben", "tenant": "south"}):
            page = self.client.get("/inbox/", params)
            self.assertContains(page, "1 unread")
            self.assertContains(page, "Reservation")
            self.assertContains(page, "&lt;script&gt;")
            for hidden in [
                "Foreign tenant",
                "Other member",
                "private-value",
                "<script>bad()",
            ]:
                self.assertNotContains(page, hidden)
            self.assertIn("no-store", page["Cache-Control"])
        notify("New booking", identity="3")
        work()
        update = self.client.get("/inbox/?fragment=1")
        self.assertContains(update, "New booking")
        self.assertContains(update, "2 unread")

    def test_scope_and_forgeries(self):
        for item in InboxEntry.objects.exclude(pk=self.item.pk):
            self.assertEqual(
                self.client.post(self.url("read", item.pk)).status_code, 404
            )
        self.assertEqual(self.client.get(self.url("read")).status_code, 405)
        self.assertEqual(self.client.post(self.url("delete")).status_code, 404)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        self.assertEqual(strict.post(self.url("read")).status_code, 403)
        self.assertFalse(InboxEntry.objects.filter(read_at__isnull=False).exists())
        self.client.force_login(get_user_model().objects.create_user("unknown"))
        self.assertEqual(self.client.get("/inbox/").status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get("/inbox/?fragment=1").status_code, 403)

    def test_actions(self):
        for action in ["read", "read", "unread", "archive", "restore"]:
            self.assertEqual(self.client.post(self.url(action)).status_code, 302)
            self.item.refresh_from_db()
            if action == "read":
                self.assertNotContains(
                    self.client.get("/inbox/?folder=unread"), "Reservation"
                )
                self.assertIsNotNone(self.item.read_at)
            if action == "archive":
                self.assertContains(
                    self.client.get("/inbox/?folder=archive"), "Reservation"
                )
                self.assertContains(self.client.get("/inbox/"), "0 unread")
        self.assertContains(self.client.get("/inbox/"), "1 unread")

    def test_replay_and_preference(self):
        notify("Reservation")
        set_preference(
            tenant="north",
            target="ada",
            channel="inbox",
            topic="bookings",
            enabled=False,
            actor="ada",
            reference="test",
        )
        notify("Suppressed", identity="3")
        self.assertEqual(work(), {"expired": 0})
        self.assertEqual(InboxEntry.objects.count(), 3)

    def test_same_delivery_twice(self):
        from mailroom.worker import _claim, _finish

        notify("Replay", identity="4")
        job = _claim()
        for _ in range(2):
            Inbox().send(job, "key")
        _finish(job, "accepted")
        self.assertEqual(InboxEntry.objects.filter(delivery=job).count(), 1)

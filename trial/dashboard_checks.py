from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TransactionTestCase
from django.urls import reverse

from mailroom.models import Delivery
from mailroom.planner import Route, enqueue
from mailroom.worker import work


class Operations(TransactionTestCase):
    def setUp(self):
        self.operator = self.login("operator")
        self.url = reverse("ops:mailroom_operations")
        for tenant in ["north", "south"]:
            enqueue(
                tenant=tenant,
                source="test",
                event_id=tenant + "-event",
                event={},
                routes=lambda tenant=tenant: [
                    Route(
                        "v1", name, "send", "private-target", {"secret": "private-body"}
                    )
                    for name in ["email", "crm", "hook", tenant + "-hidden"]
                ],
            )

        def send(job):
            if job.account == "crm":
                raise TimeoutError("private-error")

        work(send)
        self.job = Delivery.objects.get(plan__tenant="north", account="crm")
        self.foreign = Delivery.objects.get(plan__tenant="south", account="crm")
        self.detail = reverse("ops:mailroom_detail", args=[self.job.pk])
        self.data = {
            "token": str(self.job.attempt_set.get().token),
            "outcome": "yes",
            "evidence": "ticket-9",
            "verified": "on",
        }

    def login(self, name):
        user = get_user_model().objects.create_user(username=name, is_staff=True)
        user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="mailroom",
                codename__in=["view_delivery", "change_delivery"],
            )
        )
        self.client.force_login(user)
        return user

    def test_scope(self):
        page = self.client.get(self.url)
        self.assertContains(page, "north-hidden")
        self.assertNotContains(page, "south-hidden")
        page = self.client.get(self.detail)
        self.assertContains(page, "north-event")
        for secret in ["private-body", "private-error", "private-target"]:
            self.assertNotContains(page, secret)
        foreign = reverse("ops:mailroom_detail", args=[self.foreign.pk])
        self.assertEqual(self.client.get(foreign).status_code, 404)
        self.assertEqual(self.client.post(foreign, self.data).status_code, 404)
        self.login("unassigned")
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_verify(self):
        self.assertEqual(
            self.client.post(self.detail, {**self.data, "evidence": ""}).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                self.detail,
                {**self.data, "token": self.foreign.attempt_set.get().token},
            ).status_code,
            404,
        )
        response = self.client.post(self.detail, self.data, follow=True)
        self.assertContains(response, "ticket-9")
        self.assertEqual(self.client.post(self.detail, self.data).status_code, 404)
        self.assertEqual(self.job.attempt_set.get().resolved_by, str(self.operator.pk))
        self.assertEqual(
            Delivery.objects.filter(state="accepted", plan__tenant="north").count(), 4
        )
        self.assertEqual(work(lambda job: self.fail("duplicate")), {"expired": 0})

    def test_reject_only_one(self):
        self.assertEqual(
            self.client.post(self.detail, {**self.data, "outcome": "no"}).status_code,
            302,
        )
        sent = []
        work(lambda job: sent.append(job.pk))
        self.assertEqual(sent, [self.job.pk])

    def test_readonly_and_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.operator)
        self.assertEqual(client.post(self.detail, self.data).status_code, 403)
        self.login("viewer")
        self.assertNotContains(self.client.get(self.detail), "Record verified outcome")
        self.assertEqual(self.client.post(self.detail, self.data).status_code, 403)

    def test_filters_and_permission_revocation(self):
        page = self.client.get(self.url, {"account": "crm", "state": "unknown"})
        self.assertContains(page, self.detail)
        self.assertNotContains(
            page, reverse("ops:mailroom_detail", args=[self.foreign.pk])
        )
        self.assertNotContains(
            self.client.get(self.url, {"state": "failed"}), self.detail
        )
        self.operator.user_permissions.remove(
            Permission.objects.get(
                content_type__app_label="mailroom", codename="change_delivery"
            )
        )
        self.assertEqual(self.client.post(self.detail, self.data).status_code, 403)
        self.operator.user_permissions.clear()
        self.assertEqual(self.client.get(self.detail).status_code, 403)

    def test_suppression_is_visible_and_terminal(self):
        from mailroom.planner import Notification

        job = enqueue(
            tenant="north",
            source="booking",
            event_id="held",
            event={},
            routes=lambda: [
                Notification(
                    "v1",
                    "email",
                    "send",
                    "private-target",
                    {},
                    channel="email",
                    topic="news",
                )
            ],
        ).deliveries.get()
        url = reverse("ops:mailroom_detail", args=[job.pk])
        self.assertContains(self.client.get(self.url, {"state": "suppressed"}), url)
        detail = self.client.get(url)
        self.assertContains(detail, "No opt-in recorded")
        self.assertNotContains(detail, "Record verified outcome")
        self.assertEqual(self.client.post(url, self.data).status_code, 404)

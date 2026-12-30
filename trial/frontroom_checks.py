from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.test import RequestFactory, TransactionTestCase

from mailroom.contrib.frontroom import InboxBlock
from mailroom.worker import work

from .inbox_checks import notify


class FrontroomTests(TransactionTestCase):
    def test_private_block(self):
        request = RequestFactory().get("/")
        request.user = get_user_model().objects.create_user("ada")
        notify("Reservation")
        notify("Other", "south")
        work()
        block = InboxBlock()
        with self.assertRaises(ImproperlyConfigured):
            block.get_records({}, request)
        request.is_private_page = True
        self.assertEqual(
            block.get_records({}, request), {"unread": 1, "titles": ["Reservation"]}
        )
        context = {"request": request, "block_id": "inbox-test"}
        html = block.render(block.get_default(), context=context)
        self.assertIn('data-live="20"', html)
        self.assertIn('href="/inbox/"', html)
        self.assertIn("Reservation", html)
        request.is_preview = True
        preview = block.render(block.get_default(), context=context)
        self.assertNotIn("Reservation", preview)
        self.assertNotIn("data-live", preview)
        self.assertNotIn("Reservation", block.get_records({}, request)["titles"])
        self.assertEqual(block.meta.live, 20)
        self.client.force_login(request.user)
        self.assertContains(self.client.get("/inbox/"), "Reservation")

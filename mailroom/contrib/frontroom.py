"""Import only in a project with Frontroom installed."""

from django.core.exceptions import PermissionDenied
from frontroom.private import PrivateDataBlock

from mailroom.inbox import entries, unread


class InboxBlock(PrivateDataBlock):
    def get_sample(self, value):
        return {"unread": 1, "titles": ["Your booking is confirmed"]}

    def get_own(self, value, request):
        try:
            rows = entries(request)
        except PermissionDenied:
            return None
        return {
            "unread": unread(rows),
            "titles": list(
                rows.filter(archived_at=None)
                .order_by("-pk")
                .values_list("title", flat=True)[:3]
            ),
        }

    class Meta:
        template = "mailroom/frontroom.html"
        live = 20

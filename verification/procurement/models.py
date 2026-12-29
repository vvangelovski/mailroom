"""Disposable approval fixture. No models are installed by the Mailroom package."""

from django.db import models, transaction


class Purchase(models.Model):
    cents = models.PositiveIntegerField()
    high = models.BooleanField(default=False)
    state = models.CharField(max_length=16, default="submitted")
    owner = models.CharField(max_length=64, default="")
    revision = models.PositiveIntegerField(default=1)

    @transaction.atomic
    def act(self, revision, actor, action):
        row = Purchase.objects.select_for_update().get(pk=self.pk)
        if row.high or row.cents != 300000 or actor != "finance":
            raise PermissionError
        if (
            action == "approve"
            and row.state == "approved"
            and row.owner == actor
            and revision == 2
        ):
            return False
        if (revision, row.state, action) not in (
            (1, "submitted", "claim"),
            (2, "claimed", "approve"),
        ) or row.revision != revision:
            raise ValueError("Stale command")
        if action == "approve" and row.owner != actor:
            raise PermissionError
        row.state = "claimed" if action == "claim" else "approved"
        row.owner = actor
        row.revision += 1
        row.save()
        return True


class Approval(models.Model):
    purchase_id = models.PositiveIntegerField(unique=True)
    recipient = models.PositiveIntegerField()
    acknowledged = models.BooleanField(default=False)

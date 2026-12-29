from django.db import models


class Plan(models.Model):
    tenant = models.TextField()
    event_id = models.TextField()
    envelope = models.JSONField()

    class Meta:
        unique_together = (("tenant", "event_id"),)


class Delivery(models.Model):
    plan = models.ForeignKey(Plan, on_delete=models.CASCADE)
    destination = models.TextField()
    state = models.TextField(default="ready")
    attempts = models.IntegerField(default=0)

    class Meta:
        unique_together = (("plan", "destination"),)

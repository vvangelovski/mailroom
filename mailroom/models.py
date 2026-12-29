from django.db import models
from django.utils import timezone


class Plan(models.Model):
    tenant = models.CharField(max_length=128)
    source = models.CharField(max_length=128)
    event_id = models.CharField(max_length=128)
    fingerprint = models.CharField(max_length=64)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = (("tenant", "source", "event_id"),)


class Delivery(models.Model):
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="deliveries")
    rule = models.CharField(max_length=128)
    account = models.CharField(max_length=128)
    operation = models.CharField(max_length=128)
    target = models.CharField(max_length=128)
    payload = models.JSONField()
    state = models.CharField(max_length=16, default="ready")
    attempts = models.PositiveIntegerField(default=0)
    due = models.DateTimeField(default=timezone.now)
    lease = models.UUIDField(null=True)

    class Meta:
        unique_together = (("plan", "rule", "account", "operation", "target"),)
        indexes = [models.Index(fields=["state", "due"])]


class Attempt(models.Model):
    delivery = models.ForeignKey(Delivery, on_delete=models.PROTECT)
    token = models.UUIDField(unique=True)
    started = models.DateTimeField(auto_now_add=True)
    finished = models.DateTimeField(null=True)
    outcome = models.CharField(max_length=16, default="sending")
    resolution = models.CharField(max_length=128, blank=True)
    resolved_by = models.CharField(max_length=128, blank=True)
    resolved_at = models.DateTimeField(null=True)
    diagnostic = models.CharField(max_length=48, blank=True)


class Window(models.Model):
    tenant = models.CharField(max_length=128)
    account = models.CharField(max_length=128)
    available = models.DateTimeField(default=timezone.now)
    owner = models.UUIDField(null=True)

    class Meta:
        unique_together = (("tenant", "account"),)

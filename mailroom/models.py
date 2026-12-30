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
    channel = models.CharField(max_length=128, blank=True, default="")
    topic = models.CharField(max_length=128, blank=True, default="")
    default_enabled = models.BooleanField(default=False)
    suppression = models.CharField(
        max_length=48,
        blank=True,
        default="",
        choices=[
            ("opted_out", "Recipient opted out"),
            ("no_opt_in", "No opt-in recorded"),
            ("channel_block", "Channel blocked"),
        ],
    )
    state = models.CharField(max_length=16, default="ready")
    attempts = models.PositiveIntegerField(default=0)
    due = models.DateTimeField(default=timezone.now)
    not_before = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.CharField(max_length=128, blank=True, default="")
    cancellation_reference = models.CharField(max_length=128, blank=True, default="")
    lease = models.UUIDField(null=True)

    class Meta:
        unique_together = (("plan", "rule", "account", "operation", "target"),)
        indexes = [  # noqa: RUF012 - Django Meta declaration
            models.Index(fields=["state", "due"]),
            models.Index(
                fields=["due", "id"],
                condition=models.Q(state__in=["ready", "retry"]),
                name="mr_pending_due_id",
            ),
            models.Index(fields=["state", "expires_at"]),
        ]


class Attempt(models.Model):
    delivery = models.ForeignKey(Delivery, on_delete=models.PROTECT)
    token = models.UUIDField(unique=True)
    started = models.DateTimeField(auto_now_add=True)
    finished = models.DateTimeField(null=True)
    outcome = models.CharField(max_length=16, default="sending")
    resolution = models.CharField(max_length=128, blank=True)
    justification = models.CharField(max_length=128, blank=True, default="")
    restore_batch = models.ForeignKey(
        "RestoreBatch", null=True, on_delete=models.PROTECT
    )
    decision_batch = models.UUIDField(null=True, blank=True)
    resolved_by = models.CharField(max_length=128, blank=True)
    resolved_at = models.DateTimeField(null=True)
    diagnostic = models.CharField(max_length=48, blank=True)


class Window(models.Model):
    period_start = models.DateTimeField(null=True)
    used = models.PositiveIntegerField(default=0)
    failures = models.PositiveIntegerField(default=0)
    tenant = models.CharField(max_length=128)
    account = models.CharField(max_length=128)
    available = models.DateTimeField(default=timezone.now)
    owner = models.UUIDField(null=True)

    class Meta:
        unique_together = (("tenant", "account"),)


class PolicyEntry(models.Model):
    """Current preference or one independent reason for a channel block."""

    tenant = models.CharField(max_length=128)
    target = models.CharField(max_length=128)
    channel = models.CharField(max_length=128)
    kind = models.CharField(max_length=16)
    name = models.CharField(max_length=128)
    active = models.BooleanField()

    class Meta:
        unique_together = (("tenant", "target", "channel", "kind", "name"),)


class PolicyChange(models.Model):
    entry = models.ForeignKey(
        PolicyEntry, on_delete=models.PROTECT, related_name="changes"
    )
    active = models.BooleanField()
    actor = models.CharField(max_length=128)
    reference = models.CharField(max_length=128)
    created = models.DateTimeField(auto_now_add=True)


class InboxEntry(models.Model):
    delivery = models.OneToOneField(Delivery, on_delete=models.PROTECT)
    tenant = models.CharField(max_length=128)
    target = models.CharField(max_length=128)
    title = models.CharField(max_length=200)
    body = models.TextField()
    created = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True)
    archived_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=["tenant", "target", "archived_at", "-id"])]  # noqa: RUF012


class Feedback(models.Model):
    tenant = models.CharField(max_length=128)
    account = models.CharField(max_length=128)
    event_id = models.CharField(max_length=128)
    attempt = models.ForeignKey(
        Attempt, on_delete=models.PROTECT, related_name="feedback"
    )
    kind = models.CharField(max_length=24)
    received = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = (("tenant", "account", "event_id"),)


class RestoreBatch(models.Model):
    """Administrative holds placed on a restored snapshot before resuming work."""

    tenant = models.CharField(max_length=128)
    actor = models.CharField(max_length=128)
    reference = models.CharField(max_length=128)
    created = models.DateTimeField(auto_now_add=True)


class RevisionHead(models.Model):
    tenant = models.CharField(max_length=128)
    account = models.CharField(max_length=128)
    stream = models.CharField(max_length=128)
    revision = models.PositiveBigIntegerField(default=0)
    latest = models.ForeignKey(Delivery, null=True, on_delete=models.PROTECT)

    class Meta:
        unique_together = (("tenant", "account", "stream"),)


class Quarantine(models.Model):
    delivery = models.OneToOneField(Delivery, on_delete=models.PROTECT)
    actor = models.CharField(max_length=128)
    reference = models.CharField(max_length=128)
    created = models.DateTimeField(auto_now_add=True)


class InboundReceipt(models.Model):
    tenant = models.CharField(max_length=128)
    source = models.CharField(max_length=128)
    identity = models.CharField(max_length=128)
    digest = models.CharField(max_length=64)
    received = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = (("tenant", "source", "identity"),)


class Spend(models.Model):
    tenant = models.CharField(max_length=128)
    account = models.CharField(max_length=128)
    day = models.DateField()
    units = models.PositiveBigIntegerField(default=0)

    class Meta:
        unique_together = (("tenant", "account", "day"),)


class PendingEvent(models.Model):
    receipt = models.OneToOneField(InboundReceipt, on_delete=models.PROTECT)
    payload = models.JSONField(null=True)
    completed = models.DateTimeField(null=True)
    plan = models.OneToOneField(Plan, null=True, on_delete=models.PROTECT)

    class Meta:
        indexes = [models.Index(fields=["completed", "id"])]  # noqa: RUF012

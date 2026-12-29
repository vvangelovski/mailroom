"""Shared inspection cases for standalone and maintenance-lab runs."""

from base64 import b64encode
from time import perf_counter, sleep
from urllib.parse import quote

from anymail.signals import AnymailTrackingEvent, tracking
from anymail.webhooks.postmark import PostmarkTrackingWebhookView
from django.db import connection, transaction
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from mailroom.adapters import Email, HubSpot, Webhook
from mailroom.api import Notification, Route, enqueue, observe, work
from mailroom.contrib.anymail import connect
from mailroom.destinations import key
from mailroom.models import Attempt, Delivery, Feedback, PolicyEntry, Window

from .providers import HOOK_SECRET, RECIPIENT, Stopped, World, require

SMOKE = ("ok", "lost_reply", "crash", "email_crash")
CASES = SMOKE + (
    "immediate",
    "delayed",
    "throttle",
    "no_write",
    "unauthorized",
    "invalid",
    "missing_receipt",
    "superseded",
    "feedback",
    "isolation",
)


def routes(world, event):
    return [
        Route(
            "sync",
            "crm",
            "upsert",
            world.run,
            {
                "revision": 2,
                "properties": {
                    "mr_result": "inspected",
                    "firstname": "Mailroom Verification",
                },
            },
        ),
        Notification(
            "notify",
            "email",
            "send",
            world.run,
            {"run": world.run},
            channel="email",
            topic="inspection",
            default_enabled=True,
        ),
        Route("publish", "hook", "post", world.run, {"event": event, "run": world.run}),
    ]


def standalone(world):
    with transaction.atomic():
        for _ in range(2):
            enqueue(
                tenant="north",
                source="maintenance",
                event_id=world.run,
                event={"action": "inspect"},
                routes=lambda: routes(world, 1),
            )


def configure(world):
    live = world.sandbox

    class SignedReceiver(Webhook):
        def observed(self, job):
            return world.visible and world.receipts.get(key(job)) == world.run

    return override_settings(
        EMAIL_BACKEND="anymail.backends.postmark.EmailBackend",
        ANYMAIL={
            "WEBHOOK_SECRET": "lab:fixture",
            "POSTMARK_SERVER_TOKEN": live.server if live else "synthetic",
        },
        MAILROOM_CLASSIFY_ANYMAIL=True,
        TEMPLATES=[
            {
                "BACKEND": "django.template.backends.django.DjangoTemplates",
                "OPTIONS": {
                    "loaders": [
                        (
                            "django.template.loaders.locmem.Loader",
                            {"inspection": "Inspection {{ run }}"},
                        )
                    ]
                },
            }
        ],
        MAILROOM_DESTINATIONS={
            ("north", "crm"): {
                "adapter": HubSpot,
                "options": {
                    "identity": "mr_external_id",
                    "revision": "mr_revision",
                    "properties": ["mr_result", "firstname"],
                    "token": live.token if live else "synthetic",
                },
            },
            ("north", "email"): {
                "adapter": Email,
                "options": {
                    "recipient": lambda *_: world.recipient,
                    "subject": "Inspection " + world.run,
                    "text": "inspection",
                    "feedback": True,
                    "from_email": live.sender if live else "lab@example.com",
                },
            },
            ("north", "hook"): {
                "adapter": SignedReceiver,
                "options": {
                    "url": "https://receiver.invalid/notice",
                    "secret": HOOK_SECRET,
                },
            },
        },
    )


def confirm_email(world):
    message_id = next(ref for account, ref in world.journal if account == "email")
    if world.sandbox:
        # Only report acceptance after an independent, authenticated lookup.
        live = world.sandbox
        for delay in (0, 2, 4, 8):
            if delay:
                sleep(delay)
            world.calls["email_lookup"] += 1
            info = live.get(
                "https://api.postmarkapp.com/messages/outbound/"
                + message_id
                + "/details",
                live.post,
                evidence=world.responses,
            )
            if info is not None:
                break
        require(info is not None, "Postmark details unavailable")
        require(
            info["MessageID"] == message_id
            and info["Subject"] == "Inspection " + world.run,
            "Mismatched email",
        )
    uid = "verification-" + world.run

    def resolve(sender, event, esp):
        if esp == "Postmark" and event.message_id == message_id:
            return "north", "email", world.receipts[message_id]

    def permanent(sender, event, esp):
        # Anymail 15 normalizes both hard and soft bounces to "bounced".
        return esp == "Postmark" and event.esp_event.get("Type") == "HardBounce"

    connect(resolve, uid=uid, permanent=permanent)

    class SingleRecipient(PostmarkTrackingWebhookView):
        def esp_to_anymail_event(self, raw):
            event = super().esp_to_anymail_event(raw)
            # Delivery records lack the event ID present on bounces.
            if (
                event.event_type == "delivered"
                and event.message_id == message_id
                and event.recipient == RECIPIENT
                and not event.event_id
            ):
                event.event_id = "delivery-" + message_id
            return event

    def callback(record, **fields):
        req = RequestFactory().post(
            "/tracking/",
            {"RecordType": record, "MessageID": message_id, **fields},
            content_type="application/json",
            HTTP_AUTHORIZATION="Basic " + b64encode(b"lab:fixture").decode(),
        )
        require(
            SingleRecipient.as_view()(req).status_code == 200, "Tracking request failed"
        )

    def accepted():
        event = AnymailTrackingEvent(
            event_type="sent", event_id="sent-" + message_id, message_id=message_id
        )
        tracking.send(sender=World, esp_name="Postmark", event=event)

    try:
        if world.sandbox:
            accepted()
        else:
            callback("Delivery", Recipient=RECIPIENT)
        if world.fault == "feedback":
            callback("Delivery", Recipient=RECIPIENT)
            accepted()
            callback("Bounce", Type="Transient", ID=1, Email=RECIPIENT)
            callback("Bounce", Type="SoftBounce", ID=2, Email=RECIPIENT)
            require(
                not PolicyEntry.objects.filter(kind="block").exists(),
                "Temporary suppression",
            )
            callback("Bounce", Type="HardBounce", ID=3, Email=RECIPIENT)
            callback("Bounce", Type="HardBounce", ID=3, Email=RECIPIENT)
            require(
                PolicyEntry.objects.filter(kind="block", active=True).count() == 1
                and Feedback.objects.count() == 5,
                "Feedback deduplication",
            )
            enqueue(
                tenant="north",
                source="maintenance",
                event_id="blocked",
                event={},
                routes=lambda: [routes(world, 2)[1]],
            )
            require(
                Delivery.objects.get(plan__event_id="blocked").state == "suppressed",
                "Missing suppression",
            )
    finally:
        tracking.disconnect(dispatch_uid=uid)


def audit_contact(world):
    if world.sandbox:
        live = world.sandbox
        url = (
            "https://api.hubapi.com/crm/v3/objects/contacts/"
            + quote(world.identity, safe="")
            + "?idProperty=mr_external_id&properties=mr_external_id,mr_revision,mr_result"
        )
        props = live.get(url, live.hub)["properties"]
        world.calls["contact_lookup"] += 1
    else:
        props = world.contacts[world.identity]
    require(
        props["mr_external_id"] == world.identity
        and props["mr_result"] == "inspected"
        and props["mr_revision"] == ("3" if world.fault == "superseded" else "2"),
        "Contact read-back mismatch",
    )


def exercise(world, submit):
    fault = world.fault
    submit(world)
    jobs = Delivery.objects.filter(plan__tenant="north")
    require(jobs.count() == 3, "Inspection did not fan out once")
    if fault == "isolation":
        enqueue(
            tenant="south",
            source="maintenance",
            event_id=world.run,
            event={},
            routes=lambda: routes(world, 1),
        )
    try:
        work()
    except Stopped:
        require(
            fault in ("crash", "email_crash")
            and jobs.filter(state="sending").count() == 1,
            "Unexpected worker loss",
        )
        jobs.filter(state="sending").update(due=timezone.now())
        require(work()["expired"] == 1, "Lease not recovered")
    initial = dict(jobs.values_list("account", "state"))
    if fault == "throttle":
        require(jobs.filter(state="retry").count() == 3, "No retry scheduled")
        require(
            all((j.due - timezone.now()).total_seconds() > 20 for j in jobs),
            "Lost Retry-After",
        )
        work()
        require(not world.effects, "Early retry")
        jobs.update(due=timezone.now())
        Window.objects.update(available=timezone.now())
        work()
    if fault == "isolation":
        require(
            Delivery.objects.filter(plan__tenant="south", state="failed").count() == 3,
            "Tenant leak",
        )
    if fault in ("ok", "feedback", "isolation"):
        require(set(initial.values()) == {"accepted"}, "Unexpected first outcome")
    if fault in ("crash", "email_crash"):
        target = "crm" if fault == "crash" else "email"
        require(initial[target] == "unknown", "Worker loss was not held")
    if fault in ("lost_reply", "delayed", "no_write"):
        require(set(initial.values()) == {"unknown"}, "Ambiguous outcome misclassified")
    if fault == "delayed":
        list(observe("north", apply=True))
        require(jobs.filter(state="unknown").count() == 3, "Premature resolution")
    require(not list(observe("south", apply=True)), "Wrong tenant")
    world.visible = True
    if world.sandbox:
        sleep(2)
    if world.effects["crm"]:
        audit_contact(world)
    if world.effects["email"] and fault != "missing_receipt":
        confirm_email(world)
    list(observe("north", apply=True))
    work()
    result = []
    for job in jobs.exclude(plan__event_id="blocked").order_by("account"):
        account = job.account
        effects = world.effects[account]
        expected = "accepted"
        if fault in ("invalid", "unauthorized"):
            expected = "failed"
        if (
            fault == "no_write"
            or (fault == "superseded" and account == "crm")
            or (fault == "missing_receipt" and account == "email")
        ):
            expected = "unknown"
        require(
            job.state == expected,
            f"{fault}/{account}: expected {expected}, got {job.state}",
        )
        require(
            effects == int(fault not in ("no_write", "invalid", "unauthorized")),
            f"{account}: effect mismatch",
        )
        require(
            world.calls[account] == job.attempts == (2 if fault == "throttle" else 1),
            f"{account}: unexpected retry",
        )
        attempt = Attempt.objects.filter(delivery=job).latest("pk")
        latency = None
        if attempt.resolved_at:
            latency = round(
                (attempt.resolved_at - attempt.finished).total_seconds() * 1000, 3
            )
        result.append(
            {
                "account": account,
                "first": initial[account],
                "final": job.state,
                "effects": effects,
                "attempts": job.attempts,
                "resolution_ms": latency,
                "diagnostic": attempt.diagnostic,
            }
        )
    require(len(result) == 3, "Missing delivery")
    return result


def run(fault, submit=standalone, sandbox=None):
    require(fault in (SMOKE if sandbox else CASES), "Unsupported case")
    world = World(fault, sandbox)
    start = perf_counter()
    with (
        configure(world),
        world.install(),
        CaptureQueriesContext(connection) as queries,
    ):
        try:
            rows = exercise(world, submit)
        finally:
            if sandbox:
                sandbox.last_evidence = {
                    "run": world.run,
                    "calls": dict(world.calls),
                    "responses": world.responses,
                    "observed_effects": dict(world.effects),
                    "states": dict(Delivery.objects.values_list("account", "state")),
                }
    return {
        "case": fault,
        "run": world.run,
        "deliveries": rows,
        "requests": dict(world.calls),
        "queries": len(queries),
        "elapsed_ms": round((perf_counter() - start) * 1000, 2),
    }

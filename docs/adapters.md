# Delivery adapters

Compare [email, CRM and webhook routes](use-cases.md#choose-a-destination) for one inspection.

Mailroom needs only Django. Ledgerroom, Backroom and the other Roomkit packages are optional. Stop old workers, migrate the default database through 0012 and restart with consistent settings. A legacy MAILROOM_SEND callback takes precedence and bypasses the registry, including its account limits.

## Start with a dry run

In a disposable project register this account, enqueue a route for it and run `python manage.py mailroom_work --limit 10`. Debug records acceptance and logs the job ID and delivery key at INFO level. Use synthetic events. Switching adapters later does not resend accepted jobs.

```python
MAILROOM_DESTINATIONS = {
    ("workshop-1", "email"): {"adapter": "mailroom.adapters.Debug"},
}
```

## Configure the three destinations

The mapping key is exactly (tenant, account). Unknown accounts fail closed. Account names should identify one provider account within a tenant. Load secrets from deployment configuration and keep endpoints under administrator control. Never use a URL supplied by an event.

```python
import os


def recipient(tenant, target):
    # Replace this test mapping with an authorized, tenant-scoped lookup.
    return {("workshop-1", "member:9"): "demo@example.invalid"}[tenant, target]


MAILROOM_DESTINATIONS = {
    ("workshop-1", "email"): {
        "adapter": "mailroom.adapters.Email",
        "options": {
            "recipient": recipient,
            "subject": "Booking confirmed",
            "text": "bookings/confirmed.txt",
            "html": "bookings/confirmed.html",
        },
    },
    ("workshop-1", "crm"): {
        "adapter": "mailroom.adapters.HubSpot",
        "policy": {"attempts": 4, "backoff": 10, "spacing": 2},
        "options": {
            "token": os.environ["HUBSPOT_TOKEN"],
            "identity": "external_member_id",
            "revision": "booking_revision",
            "properties": ["last_booking"],
        },
    },
    ("workshop-1", "partner"): {
        "adapter": "mailroom.adapters.Webhook",
        "options": {
            "url": "https://partner.example.invalid/bookings",
            "secret": os.environ["PARTNER_SECRET"],
            "headers": {"X-Client": "workshop-1"},
            "timeout": 5,
        },
    },
}
```

A route callable for the above configuration can return this list. The email needs a [preference](preferences.md) for confirmations.

```python
from mailroom.api import Notification, Route


def routes():
    return [
        Notification(
            "v1",
            "email",
            "confirm",
            "member:9",
            {"reservation": 42},
            channel="email",
            topic="confirmations",
        ),
        Route(
            "v1",
            "crm",
            "upsert",
            "member:9",
            {"revision": 7, "properties": {"last_booking": "42"}},
        ),
        Route("v1", "partner", "notify", "desk", {"reservation": 42}),
    ]
```

Email uses Django's configured mail backend. Provide a text template, optionally HTML, and a single authorized recipient. Set an SMTP timeout below the lease duration. A positive send count confirms backend acceptance only. The X-Mailroom-Key header is informational.

## Contact projection

Use a dedicated HubSpot test account with contact read and write access. Provision a custom unique text property for identity, an application-owned revision property and an allowlist of string properties. Use a monotonically increasing positive integer revision per member. The external ID is compact JSON containing the tenant and target. Keep it stable when an email address changes.

The [contacts adapter](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/guide) uses one contact per 2026-09 batch read or upsert. A higher remote revision or conflicting data at the same revision rejects the write. An identical projection succeeds without a write. After an ambiguous write, one read can confirm matching values and revision. Check the attempt diagnostic for observed. If the result cannot be proven, review the unknown delivery before further action.

An observation proves current state, not how many downstream automations ran. Remote updates are not conditional writes. Another writer or a delayed request can still race this check. Use a single owner for these fields and reconcile unexpected changes.

For an optional live sandbox check, configure only the CRM route above against a disposable test account. Confirm one contact with last_booking 42, replay the same event, then try a new event at revision 6. The stale delivery must fail without modifying revision 7. Clean up the synthetic contact in the test account. Pull request checks use doubles. The [separate sandbox workflow](../verification/README.md#controlled-provider-smoke-test) requires dedicated test credentials.

## Webhook receiver

The adapter POSTs JSON to the configured HTTPS URL without following redirects. Custom headers must start with X- and cannot override X-Mailroom- headers. Verify the signature using the raw request bytes before parsing.

```python
import hashlib
import hmac
import time


def valid(headers, body, secret):
    stamp = headers["X-Mailroom-Timestamp"]
    key = headers["Idempotency-Key"]
    if abs(time.time() - int(stamp)) > 300:
        return False
    data = f"{stamp}.{key}.".encode() + body
    expected = "sha256=" + hmac.new(secret.encode(), data, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, headers["X-Mailroom-Signature"])
```

Reject malformed or missing headers. Deduplicate authenticated requests by delivery key in the same transaction as the receiver's business change. The key includes the tenant, source, event ID, rule, account, operation and target. Separate deployments should use distinct source or account names.

## Retry policy and extensions

Each tenant/account has one active registry lease. Spacing controls seconds between job starts, not individual API calls inside a job. HTTP 429 honors Retry-After in seconds or HTTP date format with a 60-second fallback. The larger of the provider delay and exponential backoff applies. Other accounts can proceed. Configure 1–10 attempts, 1–3600 seconds initial backoff and 0–86400 seconds spacing. Defaults are 5, 5 and 0. HTTP timeouts are per socket operation, up to 10 seconds. Set network egress controls outside Mailroom.

Register a class or its dotted path. The worker instantiates it with the options mapping and calls `send(job, key)`. A normal return means acceptance. Raise `mailroom.destinations.Rejected` for permanent refusal, `Retryable` only on definite rejection and `Uncertain` for ambiguous outcomes. Optional `observed(job)` may return True after independently confirming the intended state. Exceptions and provider bodies are excluded from attempt diagnostics. Application code must authorize each route and avoid logging secrets.

## Verification

Run `python -m django test trial.test_adapters --settings=trial.settings`. The tests direct HTTP connections to a loopback server and use Django's in-memory email backend. Run `sh ci/mailpit.sh` with Podman for the separate SMTP replay test. Both use synthetic data.

## SMTP outcomes

With Django's built-in SMTP backend the Email adapter opens the connection
before submitting a single recipient. This separates connection faults from
an ambiguous failure while sending.

| Observation | Worker outcome |
| --- | --- |
| Connection refused or timed out during open | Retry with the account's backoff and attempt limit |
| Explicit 4xx SMTP refusal at login, sender, recipient or DATA | Retry |
| Explicit 5xx refusal, unsupported SMTP feature or invalid TLS certificate | Failed |
| Disconnect or timeout during submission without a definite reply | Unknown, hold for evidence |
| Accepted DATA followed by disconnect on QUIT | Accepted |

A retry still respects expiration and current preferences. Accepted means
the SMTP server took responsibility. It does not prove delivery to the
recipient. No SMTP reply text or address is written to attempt diagnostics.
Existing unknown attempts are unchanged. Custom backends retain their own
semantics. An unclassified exception there remains unknown.

For a new adapter, raise Retryable only when no write could have happened
or a definite temporary rejection was received. Raise Rejected for definite
permanent failures. Use Uncertain when a write might have succeeded.
Implement observed(job) only when an independent read can prove the intended
effect. A negative or unavailable read alone cannot authorize a resend.

Run `python -m django test trial.test_smtp --settings=trial.settings` to
exercise scripted loopback SMTP refusals and dropped replies. Connection
and authentication failures are injected at the backend boundary.

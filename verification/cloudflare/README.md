# Cloudflare sandbox relay

The Worker in [relay.ts](relay.ts) implements the [Postmark recovery rehearsal](../RECOVERY.md).
It is optional and independent of the Django package. Use it only for the
dedicated sandbox. No Cloudflare account is required for tests.

## Run locally

From the Mailroom checkout with Python 3.12+, Node 24, npm and the
[maintenance lab dependencies](../README.md) available, run

```sh
(cd verification/cloudflare && npm ci && npm test)
MAILROOM_CLOUDFLARE=1 sh verification/maintenance.sh
```

The first command compiles TypeScript and runs contract tests with Cloudflare's
local workerd runtime. Rebuild after changing relay.ts. The second adds five
inspection tests per dispatcher alongside the Python relay tests. Supply the
path to django-roomkit as the script's first argument for a different checkout.

The driver exchanges requests and responses with Python through a temporary
directory. It calls the Worker through a service binding. Only the test driver
can access that directory. The Worker uses the real Durable Object runtime
with ephemeral storage. The test-only subclass in fixture.js checks the
alarm deadline, invokes the alarm handler early, then advances the stored
deadline and checks cleanup. The tests do not wait for an actual four-minute
timer. Wrangler loads relay.ts directly and excludes the test driver and fixture.

## Protocol

| Request | Credential | Result |
| --- | --- | --- |
| PUT /attempt | Bearer key and X-Attempt UUID | Reserve the slot for four minutes, or 409 if busy |
| POST /delivery | Basic auth as postmark | Keep a matching Delivery, acknowledge exact replays and unrelated valid callbacks, reject conflicting evidence with 409 |
| GET /attempt | Bearer key and X-Attempt UUID | 204 pending, 200 with evidence, 404 absent or expired |
| DELETE /attempt | Bearer key and X-Attempt UUID | 204 after removing the matching reservation and alarm |

The Worker authenticates requests before accessing the shared Durable Object.
All reservations use one named object to match the serialized provider-sandbox
job. A transaction protects each state change. Reads enforce the deadline even
if alarm execution is late. A delayed alarm checks the current deadline before
deleting anything. The stored fields are the attempt, deadline, recipient,
message ID, record type and correlation proof. The runner verifies the proof
and cross-checks the message against Postmark before confirming a delivery.
Treat this as temporary storage of synthetic data. Deletion from the active
slot does not guarantee erasure from provider backups.

## Configuration for later deployment

Use [wrangler.jsonc](wrangler.jsonc) from this directory. It declares the
INBOX binding and the initial SQLite-backed Inbox migration. Provision two
different, random, URL-safe ASCII secrets of at least 32 characters as Worker
secrets. Keep them out of the repository and Wrangler configuration.

| Worker secret | Matching value |
| --- | --- |
| POSTMARK_CALLBACK_PASSWORD | Basic password for Postmark's outbound Delivery webhook |
| VERIFY_CALLBACK_KEY | Secret of the same name in the GitHub provider-sandbox environment |

The Worker needs no Postmark server token. Missing, short or identical
credentials disable the endpoints. Keep request bodies, headers and recipient
addresses out of logs. Configure the webhook with the Worker HTTPS origin
plus /delivery, then set VERIFY_CALLBACK_URL to that origin without a path.
Follow [the rehearsal checklist](../RECOVERY.md) for the live checks.
The repository workflow runs local tests only for the Worker code. It never
publishes the Worker or changes Cloudflare secrets.

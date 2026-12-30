# Verify outbound delivery

This checkout-only suite exercises Mailroom's worker and its real HubSpot,
email and signed webhook adapters. It uses synthetic inspections and no
production database. Run in a separate process. The harness temporarily
replaces network clients and must never run in a web server or shared worker.

[Compare five delivery strategies, run crash tests and measure queue growth](BENCHMARKS.md#m75-comparison).
[Provider conformance](../docs/conformance.md) uses the same inspection seed.

## Reproduce offline

From the Mailroom repository root, use a fresh Python 3.12 environment.

```sh
python -m pip install -r verification/requirements.txt
python -m django test verification.tests --settings=verification.settings
python -m verification.runner --report simulation.json
```

The runner uses a disposable in-memory SQLite database. Each scenario queues
one inspection twice inside an atomic transaction. A separate receiver journal
counts applications before faults are injected. The independent checks compare
the resulting destination states, attempts, effects, remote revision and
recipient policy. Each case starts clean. No credentials are read in simulation.

For the actual inspection API, use a sibling django-roomkit checkout at
219a6588b1455762732489cac483fb8066a096af. Alternatively pass its path to
the script. Install optional lab dependencies first.

```sh
python -m pip install -r ../django-roomkit/examples/maintenance/requirements-rooms.txt
sh verification/maintenance.sh ../django-roomkit
```

The script puts this Mailroom checkout first on the import path. It runs the
plain, engine and simple dispatchers. Each test posts the same authenticated
inspection twice, verifies the resulting work order and single event, and
replaces only the lab's notification routes. The existing callback vs outbox
comparison and local photo/notice tests run alongside the provider cases.
For PostgreSQL install psycopg with its binary extra and set LAB_POSTGRES=1,
PGHOST, PGUSER and PGPASSWORD for a disposable server with test database
creation permission. The workflow runs both databases.

## What the experiment measures

| Injection | Required observation |
| --- | --- |
| Normal, replayed inspection | One applied effect at each of three destinations |
| Lost replies with immediate evidence | CRM and signed receiver confirm on read, email uses tracking |
| Lost replies with a blocked read | Hold all three until evidence is available |
| Delayed evidence | A first empty sweep cannot authorize replay |
| Stop after CRM or email acceptance | Recover the expired lease and confirm without a second write |
| 429 before acceptance | Respect Retry-After, then succeed once |
| Timeout before any write | Three unresolved deliveries, zero effects |
| 400 or 401 | Explicit failures without retries |
| Newer CRM revision | No stale confirmation or overwrite |
| Missing email receipt | Hold the accepted but unconfirmed email |
| Duplicate and reordered tracking | Deduplicate, preserve acceptance and suppress only on a definitive hard bounce |
| Same identity in an unconfigured tenant | No calls from the second tenant |

The stop is an exception before local acknowledgement. The test advances
lease and throttle deadlines instead of waiting for wall time. The signed
receiver always runs in process and verifies the HMAC, timestamp and run ID.
The simulated Postmark callbacks pass through Anymail's authenticated Django
view. Single-recipient delivery events get a stable ID from the message ID.
The fixture checks the original Postmark bounce type because Anymail 15.3
normalizes hard and soft bounces to the same reason. These are explicit
verification policies, not changes to the library defaults.

Expected simulation totals are 42 primary deliveries, 14 initially unknown,
nine resolved by evidence and five held. Three held calls never reached a
receiver. Two took effect without adequate confirmation. Only the journal
can distinguish them. The extra blocked notification and tenant probes are
asserted separately. Reported SQL counts include verification queries.
Resolution times measure the recorded unknown-to-resolution interval.
The p95 uses nearest rank. Holds per thousand measure outstanding review
work in this fault mix, not observed manual interventions or production rates.
The runner exits nonzero on any discrepancy. Summary counts cover completed
cases only. Save the failed stage and inspect evidence before repeating a run.

## Controlled provider smoke test

1. Use a dedicated [HubSpot developer test account](https://developers.hubspot.com/docs/getting-started/account-types).
   Grant the integration contact read/write, contact property read access
   (`crm.schemas.contacts.read`) and access to
   [account details](https://developers.hubspot.com/docs/api-reference/legacy/account/account-information/guide).
   Create three single-line text contact properties named mr_external_id
   (enable **Require unique values** during creation), mr_revision and
   mr_result. Disable downstream
   automations. A synthetic first name is included.
2. Use a [Postmark sandbox server](https://postmarkapp.com/developer/user-guide/sandbox-mode/server-sandbox-mode)
   with an authorized sender. The sandbox recipient uses the local part
   `inspection` on the sender domain to satisfy Postmark's pending approval
   rule (error 412). Offline simulations still use inspection@example.com.
   The runner checks the server ID and Sandbox mode before any writes.
3. Create the GitHub environment provider-sandbox. Restrict it to main and
   configure required reviewers. Store VERIFY_HUBSPOT_TOKEN and
   VERIFY_POSTMARK_TOKEN as environment secrets. Set VERIFY_HUBSPOT_ID,
   VERIFY_POSTMARK_ID and VERIFY_SENDER as environment variables. Use numeric
   IDs, the Postmark server token and the sender email address.
4. Live sandbox checks run Tuesdays at 06:17 UTC after simulation passes.
   For an extra run, dispatch Provider verification on main with the sandbox
   input selected. Pull requests, pushes (including merges to main) and
   manual runs with all inputs unchecked run simulation only. Environment
   approvals still apply. Review sandbox.json after each live run.
   For local execution use the same five values in the process
   environment and run the following command from a trusted checkout.

```sh
VERIFY_MODE=sandbox python -m verification.runner --sandbox --report sandbox.json
```

Before any writes, the runner reads the HubSpot contact property definition.
It requires an active `mr_external_id` with `hasUniqueValue` set to boolean
true. Missing permissions, unreadable metadata or a non-unique property stop
the run with a diagnostic in sandbox.json. A successful check records
`mr_external_id_unique` in the report.

Both provider accounts must pass preflight. The account endpoints must report
DEVELOPER_TEST and Sandbox with the expected IDs. Missing evidence stops the
run. Four cases cover success, lost acknowledgements and separate CRM and
email worker exits. Each case reserves at most one CRM write and one email
submission. The full run allows at most 48 provider requests. No automatic
deletion occurs. Inspect and remove synthetic contacts by the mr_external_id
value ["north","RUN_ID"] in the test account after review. Postmark subjects
contain the same run ID. Keep test accounts isolated from production.

The transport captures the provider's response before withholding it from
the worker. A separate contact read and Postmark outbound detail lookup
verify the remote records. The harness emits a correlated sent signal after
checking the message ID and subject. This uses privileged test evidence.
It does not demonstrate that a production app can recover a missing message
ID, authenticate a public callback, or prove recipient delivery. Live bounces,
outbound signed webhook transport and provider throttling remain simulated.
The [separate Postmark rehearsal](RECOVERY.md#recorded-aws-run) tested a public inbound callback. A real
timeout before capture can leave a write unobserved. Always investigate the
run ID before repeating a failed case. No response bodies, credentials or
recipient addresses belong in the JSON report.

## Diagnose a timeout

[Check setup without sending](RECOVERY.md#check-configuration-without-sending)
before spending another message. Use recovery-only when you need the real
callback. Full verification also exercises CRM writes and email detail reads.

The sandbox harness retries a timed-out read once after 250 ms. Each request
has a six-second transport timeout. This covers GETs and the read-only
HubSpot batch read, even though that API uses POST. The full suite debits
each attempt from the same 48-request budget. The recovery rehearsal counts
provider reads separately and uses bounded polling. The timeout wrapper
never retries a submission, contact upsert, reservation or deletion.

Look at `read_timeouts` in the JSON report. Each entry contains the operation,
attempt number, elapsed milliseconds since the logical read began, remaining
request credits (null without the shared budget), and whether a retry was
scheduled. A recovered timeout can appear on a passing run. Poll counters
measure logical checks, not HTTP attempts. A missing
receipt does not establish rejection. Keep the hold and investigate.

## Cloudflare relay benchmark

[Run the local Worker tests](cloudflare/README.md#run-locally) to compare
the SQLite-backed Durable Object with the Python relay using the same
maintenance inspections. CI runs both against simulated providers. No
Cloudflare credentials or public endpoint are required.

## AWS relay benchmark

The [AWS stack and test instructions](aws/README.md) run the same inspections
through the inline Lambda handler with simulated DynamoDB. CI checks the
template and exercises all three relays without cloud credentials.

## Public callback verification

The [separate recovery step](RECOVERY.md) uses the maintenance lab and one
additional sandbox send. It runs after the standard four cases when the
callback origin is configured. Check the postmark-recovery artifact
independently of sandbox.json. For a relay change, choose **Run only Postmark
recovery** on main to skip the four cases. That run produces no sandbox.json.

## Recorded sandbox run

[Run 52504246479](https://github.com/vvangelovski/mailroom/actions/runs/52504246479)
passed on 29 December 2026 at [361e39c](https://github.com/vvangelovski/mailroom/tree/361e39c318581340bf82d5d4ca0c137188e46cf7).
The sandbox job verified the unique HubSpot property and exercised two
external services plus an in-process signed webhook receiver.

| Case | Initially unknown | Postmark detail reads | Final result |
| --- | --- | ---: | --- |
| Normal | None | 2 | 3 accepted |
| Replies withheld | CRM, email, webhook | 3 | 3 accepted |
| CRM worker interrupted | CRM | 3 | 3 accepted |
| Email worker interrupted | Email | 3 | 3 accepted |

Each of the 12 deliveries had one attempt and one recorded effect. Four
external outcomes and one local webhook outcome went from unknown to
confirmed. The harness recorded 32 network requests, including 11 Postmark
detail reads. It found zero duplicate effects, false acceptances or holds.
The webhook never crossed the network.

HubSpot read-back checked the external ID, revision and inspection result.
The harness captured the Postmark ID before simulating lost replies, then
checked the ID and subject via the details API and emitted a correlated
signal. The worker interruptions were injected exceptions. There was no
public callback or real inbox delivery. Two to three reads per submission
describe this run only. They are not a suggested retry limit.

The separate 42-delivery simulation deliberately includes missing evidence.
Its five unresolved outcomes are expected. Never add the two samples
together to estimate a real-world recovery rate.

## Milestone 22 worker interruption

Run `sh verification/maintenance.sh` from the Mailroom checkout with the
sibling maintenance dependencies installed. Each dispatcher submits real
inspection commands. For the interruption cases the inspection has a single
email route. An independent worker uses Anymail to construct a Postmark
request. The parent intercepts the simulated submission through a pipe and
assigns the message ID on the receiver side. It kills the worker before any
reply, advances the lease deadline and starts a fresh worker on the same
test database. A second submission fails the test.

A Delivery callback before restart or after expiry must recover the attempt.
A repeated callback must produce one receipt. With no callback the attempt
must survive two observation sweeps as unknown. SQLite uses a temporary file.
The PostgreSQL job uses the Django test database and inherited PG settings.
These cases use the Django test client and do not exercise public HTTPS or
provider webhook configuration. They are separate from the 42-delivery report.

## Provider outage

Run the maintenance dependencies and tests described above with the workload
size set explicitly. No provider secrets or live calls are involved.

```sh
export MAILROOM_OUTAGE_REPORTS="$(mktemp -d)"
MAILROOM_INSPECTIONS=1000 sh verification/maintenance.sh
```

The local smoke workload defaults to 20 and accepts 10–1,000 inspections.
The verification workflow requests 1,000 for each dispatcher on SQLite and
PostgreSQL and uploads the six JSON reports as `maintenance-outage`.

The lab submits real inspection commands with one simulated dispatch each.
The provider loses ten replies. Eight sends take effect and two are explicitly
rejected in the independent provider journal. The account pauses at ten
failures, leaving 990 queued at full size. On restoration, six positive reads
resolve automatically. The operator script previews and applies a file of
two confirmations and two verified rejections using the journal. Only the
rejections are sent again. The lab checks every accepted result against
the recorded effects and fails on any missing or repeated effect.

The six automatic results out of ten holds and four manual decisions are
fixture inputs. They are not estimates of production recovery rates.
Drain time includes the scripted operator actions and final queue processing.
The benchmark advances the worker clock by 61 seconds to cross the cooldown
and reports that separately. SQL counts cover inspection creation, delivery,
recovery and assertions. Provider writes include the two rejected submissions.

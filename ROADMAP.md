# Mailroom release roadmap

**Current decision · 30 December 2026** — Prepare a limited pilot of
`0.1.0b1.dev1`. Keep the pilot to one business event with a known cost for a
duplicate or missed action. The following release criteria are proposed.
There is no scheduled release date.

## Evidence in hand

- [Sandbox verification](verification/README.md#recorded-sandbox-run)
  confirmed five initially unknown outcomes across 12 deliveries without
  resending. The four inspections used HubSpot, Postmark and a local receiver.
- [Fault simulation](verification/README.md#what-the-experiment-measures)
  left five of 42 deliveries held when evidence was insufficient. Three had
  no effect and two succeeded. A missing receipt cannot distinguish them.
- [Maintenance comparison](https://github.com/vvangelovski/django-roomkit/blob/219a6588b1455762732489cac483fb8066a096af/examples/maintenance/delivery.md)
  exercises callbacks, an event outbox and Mailroom. CI runs all three
  inspection dispatchers on SQLite and PostgreSQL.

## Milestone 22 · Recovery after worker loss

The [maintenance lab](verification/README.md#milestone-22-worker-interruption)
now kills and restarts a worker with a simulated Postmark receiver. The
inspection recovers from authenticated feedback before or after lease expiry.
Without evidence it remains held. The live sandbox run above retained IDs.
The separate M23 rehearsal below covers loss of the ID.

## Milestone 23 · Live callback rehearsal

The [rehearsal](verification/RECOVERY.md) connects the maintenance worker
loss test to an authenticated relay and an independent Postmark record count.
Offline cases cover missing, mismatched and duplicate evidence. [Run 52558785650](verification/RECOVERY.md#recorded-aws-run)
passed on main with one provider match, one receipt and no operator action.
The earlier four-inspection run retained the IDs and tests a different failure.

## Milestone 24 · Operator recovery

The [maintenance outage exercise](verification/README.md#provider-outage)
tests the account cooldown, automatic confirmation, reviewed decisions and
backlog recovery. The operator can use commands or the optional Backroom
dashboard. The exercise scripts the availability of evidence. A pilot still
needs a human rehearsal and a measurement of staff time.

## Milestones 25–29 · Evidence for the pilot

| Milestone | Delivered | Remaining validation |
| --- | --- | --- |
| 25 | [Process interruption and contention tests](verification/EVALUATION.md#worker-interruption-and-concurrency) | Verify row locks on PostgreSQL CI and rehearse process loss on the pilot infrastructure. |
| 26 | [10k and 100k queue measurements](verification/EVALUATION.md#queue-size-and-cost) and opt-in tenant rotation | Measure real provider latency and concurrent tenant loads. |
| 27 | [Archival, restore holds and upgrade checks](docs/lifecycle.md) | Rehearse a full backup restore with the pilot operator. |
| 28 | [Provider contract suite](docs/conformance.md) with three fixture patterns | Validate a third-party implementation. |
| 29 | [Four-strategy comparison](verification/EVALUATION.md) with and without receiver deduplication | Repeat with the intended broker and delivery policy. |

## Milestone 30 · AWS callback relay

The [CloudFormation stack](verification/aws/README.md) runs the shared relay
protocol on Lambda with conditional DynamoDB writes. The maintenance lab
exercises the embedded handler with simulated providers across all dispatchers.
The deployed AWS relay passed one live sandbox rehearsal. Cloudflare remains
an optional alternative tested locally. The [feasibility study](FEASIBILITY.md#m45-feasibility-review)
prioritizes read-timeout diagnosis, zero-send setup checks and evidence isolation
before broader rollout.

## Milestones 31 to 35 · Verification and operations

| Milestone | Available in this checkout | Still to validate |
| --- | --- | --- |
| 31 | [Bounded verification reads](verification/README.md#diagnose-a-timeout), request budgets and redacted timeout reports | Review the next scheduled full provider run. |
| 32 | [Zero-send setup check](verification/RECOVERY.md#check-configuration-without-sending) | Run against the deployed sandbox once the workflow reaches main. |
| 33 | [Shared replay and isolation tests](verification/RECOVERY.md#check-evidence-isolation) across three local relays | Run the opt-in probe on an independent disposable deployment. |
| 34 | [Two-workload comparison](verification/BENCHMARKS.md) and mixed tenant latency reports | Repeat with private Flowroom, PostgreSQL and a production broker. |
| 35 | [Database snapshot drill](verification/BENCHMARKS.md#restore-drill) with replay protection | Run the PostgreSQL clone path and time a human-led rehearsal. |

## Milestones 36 to 45 · Worker cost and optional AWS

| Milestone | Available in this checkout | Remaining evidence |
| --- | --- | --- |
| 36 | [SQL profiles](verification/BENCHMARKS.md#worker-cost-before-and-after), joined plans and conditional account reservation | Reduce cold-path latency and measure on PostgreSQL |
| 37 | [Native batch claims and completion](docs/providers.md#native-batches) with independent leases | Repeat with production request sizes |
| 38 | Delivery-only row locks, locked-plan regression and [tenant waits](verification/BENCHMARKS.md#mixed-tenants) | Validate concurrent PostgreSQL workers in CI |
| 39 | [Capabilities](docs/providers.md#interpret-capabilities) for retry ownership, evidence and deduplication | Independent adapter review |
| 40 | [Completion observer and optional OpenTelemetry](docs/providers.md#observe-worker-completions) | Test exporter overhead under load |
| 41 | [Optional SDK and offline contracts](docs/aws.md#verify-without-aws-access) | Exercise scoped AWS roles |
| 42 | [SES v2 single-recipient sends](docs/aws.md#configure-a-destination) and signed attempt correlation | Verify a regional sender |
| 43 | [SNS through SQS](docs/aws.md#process-ses-feedback), replay handling and suppression | Rehearse live redrive and complaints |
| 44 | [SQS standard and FIFO](docs/aws.md) with per-entry outcomes | Verify consumer deduplication across retries |
| 45 | [EventBridge partial results and disposable probe](docs/aws.md#optional-live-probe) | Run the optional stack in an isolated account |


## Milestones 46 to 50 · Pilot rehearsal

| Milestone | Implemented | Evidence still required |
| --- | --- | --- |
| 46 | [Tenant-scoped wake-ups](docs/pilot.md#upgrade-and-wake-one-delivery) and paired latency tests | End-to-end dispatch latency including provider calls |
| 47 | Pending-order index and [sustained queue benchmark](verification/BENCHMARKS.md#m46-to-m50-follow-up) | PostgreSQL 0011 migration, four-worker throughput and actual query plans |
| 48 | [Manual AWS probe](docs/aws.md#manual-github-actions-run) with delivery-key checks | Receipt artifact from a dedicated live stack |
| 49 | [Operator drill](docs/pilot.md#rehearse-an-outage) with two reviewed attempts and one unresolved hold | Timed human investigation and recovery under load |
| 50 | [Cohort reconciliation](docs/pilot.md#evaluate-the-first-cohort) with explicit release blockers | Real pilot evidence and independent release review |

## Milestones 51 to 75 · Beta preparation

| Work | Implemented in the candidate | Acceptance evidence |
| --- | --- | --- |
| M51–M55 | Cold plan insertion, lease-fenced completion, grouped enqueue, indexed claims and SQL budgets | [Measured throughput and remaining SQL gap](verification/BENCHMARKS.md#m75-comparison). PostgreSQL CI still required on this candidate. |
| M56–M60 | Declarative events, Django email backend, typed SDK protocols, development mailbox and system checks | [Executable adoption walkthrough](docs/adoption.md) and [provider fixtures](docs/conformance.md#optional-sdk-contracts) |
| M61–M65 | Adaptive account delay, revision guard, quarantine records, 30 simulated outage days and in-flight upgrade test | [Upgrade contract](docs/release.md). Rehearse concurrent mixed-version deployment separately. |
| M66–M70 | Standalone dashboard, evidence history, signed bulk decisions, Prometheus and OpenTelemetry measurements, capacity estimates | [Console guide](docs/console.md) and shared permission, isolation and replay tests |
| M71–M75 | [Discarded SES reply](docs/aws.md#rehearse-a-discarded-ses-reply), expanded benchmark, privacy checks, API contract and development distributions | [Release decision](docs/release.md#release-decision). No live AWS result, independent operator study or published beta yet. |

## Before the first pilot

| Question | Evidence required to proceed |
| --- | --- |
| What happens when the sender never learns the message ID? | Lose the response before capturing the ID. Confirm through independently authenticated correlation or retain a hold through repeated sweeps. Verify one submission. |
| Can another tenant or a stale callback resolve the wrong attempt? | Exercise a public test endpoint with valid, forged, duplicate, delayed and mismatched feedback. Only authenticated evidence for the correct attempt may change state. Verify soft bounces do not create permanent blocks. |
| Can staff resolve an outage safely? | Assign a tenant operator, agree on an alert age and rehearse the [recovery procedure](docs/use-cases.md#investigate-a-missing-reply). Demonstrate both a confirmed write and a case that must stay held. |
| Does recovery survive a process exit? | Kill a disposable worker after remote acceptance. Restart it, expire its lease and compare attempts with the receiver journal. Repeat the local process test in the pilot environment. |

## During the pilot

Choose one tenant and record the baseline using existing history or a
simulation. Never submit the same real action through both paths. For each
destination, record intended deliveries, attempts, observed effects, unknown
outcomes, automatic resolutions, oldest hold and operator minutes. Report
raw counts and interventions per 1,000 deliveries. Track provider reads
separately from writes to estimate quota use.

Pause expansion on any unexplained duplicate, silent loss, false confirmation
or cross-tenant disclosure. Preserve evidence, investigate and add a
regression test. Compare the review backlog with the team's agreed capacity
before adding another tenant.

## Before publishing 0.1

- Publish the pilot findings with denominators, unresolved cases and limits.
  Document the expected investigation workload and the provider settings used.
- Have an independent developer implement a [provider](docs/providers.md).
  Review the experimental receipt interface against that experience.
- Exercise upgrades with queued, leased and held jobs. Verify the built
  distribution, migrations and supported Django/Python combinations in CI.
- Verify the distribution name and publish release notes covering opt-in
  classification, suppression changes and rollback procedures.

Defer new channels, a shared worker with Ledgerroom and automatic replay
policies until pilot evidence identifies a concrete need. Keep planning,
provider dispatch and reconciliation independently usable.

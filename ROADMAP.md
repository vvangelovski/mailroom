# Mailroom release roadmap

**Current decision · 29 December 2026** — Prepare a limited pilot of
`0.1.0.dev0`. Keep the pilot to one business event with a known cost for a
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
Public callback validation remains open.

## Milestone 23 · Live callback rehearsal

The [rehearsal](verification/RECOVERY.md) connects the maintenance worker
loss test to an authenticated relay and an independent Postmark record count.
Offline cases cover missing, mismatched and duplicate evidence. Keep the live
gate open until a main run produces a passing postmark-recovery artifact.
The earlier sandbox run cannot establish this result.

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

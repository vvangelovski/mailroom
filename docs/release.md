# Beta preparation and upgrade contract

The local distribution is `django-mailroom 0.1.0b1.dev1`. This is a development
build for adoption rehearsals. No final beta has been published by this work.

## Compatibility boundary

Use Python 3.12+ and a Django 5.2 or 6.x version that supports your Python
interpreter. Only Django is required at runtime. The documented v1
[application and provider entry points](providers.md) retain their existing
signatures and outcomes. Do not integrate against private worker functions,
SQL, tables or diagnostic strings. The additions in this build are opt-in
and remain experimental pending independent review.

- [Declarative events, bulk planning, ordered streams and queued Django email](adoption.md)
- [Dashboard, failure review, adaptive delay and capacity estimates](console.md)
- [Optional provider interfaces](conformance.md) and [AWS verification](aws.md)

The event identity is the tenant, source and event ID. Never use the
reserved sources `mailroom.revision` and `mailroom.email` for application
events. Treat event payloads as immutable JSON. A receiver may apply an
effect after the caller times out. No interface promises exactly-once delivery.

## Upgrade from schema 0011

1. Preserve a backup, record active leases and holds, and rehearse the
   [restore procedure](lifecycle.md). For an older database apply the
   [pending index migration](pilot.md#upgrade-and-wake-one-delivery) first.
   The optimized SQLite scanner explicitly uses this index.
2. Keep new features disabled. Apply `python manage.py migrate mailroom`.
   Migration 0012 adds revision heads and quarantine records without rewriting
   delivery or attempt rows. Use the default database. Run
   `python manage.py check` on the deployed configuration.
3. Replace workers gradually with consistent account configuration.
   Let active calls finish. An expired lease goes to investigation.
   Compare queue counts and audit history before enabling new producers.
   SQLite still requires one worker. Use PostgreSQL for concurrent workers.
4. Enable one new path per tenant. Keep old workers away from new routes
   and policy keys until the rollout is complete. Monitor unresolved outcomes.

The [migration test](../trial/test_beta.py) carries ready, leased and
unknown deliveries across 0011 to 0012. It does not simulate two deployed
worker versions sharing a live database. For rollback, pause producers,
drain new-only work and remove new settings before reverting code. Leave
0012 installed. Reversing it destroys revision and quarantine history.
Never replay held work as part of rollback.

## Verify a distribution

```sh
python -m pip install build twine ruff
ruff check .
ruff format --check .
python -m build
python -m twine check --strict dist/*
python -m venv /tmp/mailroom-adoption
/tmp/mailroom-adoption/bin/python -m pip install dist/*.whl
/tmp/mailroom-adoption/bin/python -I ci/tutorial.py
/tmp/mailroom-adoption/bin/python -I ci/standalone.py
/tmp/mailroom-adoption/bin/python -I ci/beta.py
```

Use a clean dist directory and a new environment. The [adoption rehearsal](adoption.md)
asserts that optional packages are absent. Test the standalone dashboard with
`python -m django test trial.dashboard_checks --settings=trial.console_settings`.
The [benchmarks](../verification/BENCHMARKS.md) require separate lab dependencies.

## Release decision

Keep publication manual. Require PostgreSQL CI on the candidate, including
the stale lease, migration, retry and multi-worker tests. Check the actual
provider configuration with an independent integrator. Record a human
operator drill, a reconciled pilot cohort, and the release owner's decision.
For AWS support require the [dedicated probe](aws.md#manual-github-actions-run)
with a matched lost reply. A successful simulation or an older Postmark
relay run cannot establish this. Do not condition installation of the Django
core on AWS credentials.

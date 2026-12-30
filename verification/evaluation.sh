#!/bin/sh
# Optional checkout-only experiments. No provider credentials or network.
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
cd "${1:-$root/../django-roomkit}/examples/maintenance"
export MAILROOM_COMPARE=1
export PYTHONPATH="$root${PROCUREMENT:+:$PROCUREMENT}${PYTHONPATH:+:$PYTHONPATH}" LAB_ROOMS=1 LAB_BACKEND=simple
scratch=$(mktemp -d)
trap 'rm -f "$scratch/inspection.sqlite3"; rmdir "$scratch"' EXIT
export MAILROOM_LAB_DB="$scratch/inspection.sqlite3"
python manage.py test --settings=verification.lab_settings verification.restore verification.contention verification.scale verification.crashes verification.conformance verification.comparison.Comparison verification.comparison.Procurement verification.throughput verification.rehearsal

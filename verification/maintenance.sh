#!/bin/sh
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
cd "${1:-$root/../django-roomkit}/examples/maintenance"
export PYTHONPATH="$root${PYTHONPATH:+:$PYTHONPATH}" LAB_ROOMS=1
scratch=$(mktemp -d)
trap 'rm -f "$scratch/inspection.sqlite3"; rmdir "$scratch"' EXIT
export MAILROOM_LAB_DB="$scratch/inspection.sqlite3"
for backend in plain engine simple; do
    echo "Maintenance inspection with $backend"
    LAB_BACKEND=$backend python manage.py test --settings=verification.lab_settings verification.maintenance jobs.delivery_benchmark jobs.test_rooms.Integration
done

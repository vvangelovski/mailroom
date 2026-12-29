#!/bin/sh
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
export VERIFY_REPORT="$PWD/recovery.json"
cd "${1:-$root/../django-roomkit}/examples/maintenance"
export PYTHONPATH="$root${PYTHONPATH:+:$PYTHONPATH}" LAB_ROOMS=1 LAB_BACKEND=simple
unset LAB_POSTGRES
scratch=$(mktemp -d)
trap 'rm -f "$scratch/inspection.sqlite3"; rmdir "$scratch"' EXIT
export MAILROOM_LAB_DB="$scratch/inspection.sqlite3"
python manage.py test --settings=verification.lab_settings verification.live_recovery.LiveRecovery

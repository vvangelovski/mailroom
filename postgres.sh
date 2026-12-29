set -eu
export POSTGRES_PASSWORD=$(openssl rand -hex 20)
id=$(podman run --rm -d -p 127.0.0.1::5432 -e POSTGRES_PASSWORD docker.io/library/postgres:16-alpine)
trap 'podman stop "$id" >/dev/null' EXIT
export PGPORT=$(podman port "$id" 5432/tcp|cut -d: -f2) PGHOST=127.0.0.1 PGUSER=postgres PGPASSWORD=$POSTGRES_PASSWORD
for attempt in {1..60}; do
    if podman exec "$id" pg_isready -h 127.0.0.1 -U postgres; then break; fi
    if [ "$attempt" = 60 ]; then exit 1; fi
    sleep 1
done
MAILROOM_POSTGRES=1 python -m django test trial --settings=trial.settings

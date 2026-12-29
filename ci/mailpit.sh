#!/bin/sh
set -eu
engine=${MAILROOM_ENGINE:-podman}
id=$("$engine" run -d --rm -p 127.0.0.1::1025 -p 127.0.0.1::8025 docker.io/axllent/mailpit@sha256:1f1a10999bb1ff72519f4d2693b1e08d878dd90f3beeb6abb5ecf1889f960721)
trap '"$engine" stop "$id" >/dev/null' EXIT
smtp=$("$engine" port "$id" 1025/tcp | cut -d: -f2)
web=$("$engine" port "$id" 8025/tcp | cut -d: -f2)
python -m ci.smtp_check "$smtp" "$web"

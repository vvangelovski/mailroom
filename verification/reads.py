"""Retry only explicitly idempotent reads. Never record request data."""

from time import monotonic, sleep

import requests


def bounded_read(operation, call, diagnostics, *, remaining=None):
    start = monotonic()
    for attempt in range(1, 3):
        try:
            return call()
        except (requests.Timeout, TimeoutError):
            left = remaining() if remaining else None
            retry = attempt == 1 and left != 0
            diagnostics.append(
                {
                    "operation": operation,
                    "attempt": attempt,
                    "elapsed_ms": round(1000 * (monotonic() - start)),
                    "remaining_requests": left,
                    "retry": retry,
                }
            )
            if not retry:
                raise
            sleep(0.25)

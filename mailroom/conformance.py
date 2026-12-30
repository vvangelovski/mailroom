"""Optional provider contract suite. Run against isolated fixtures only."""

from copy import deepcopy

from .destinations import deliver, key
from .sdk import Adapter, Rejected, Retryable, Uncertain


def verify_provider(factory, job, *, capability="receipt"):
    """Exercise a provider fixture under explicit failure and lookup scenarios.

    The factory receives a scenario name and returns a fresh provider, never a
    production client. See docs/conformance.md for the required fixture responses.
    """
    if capability not in ("receipt", "observed", "send"):
        raise ValueError("Unknown verification capability")
    original = deepcopy(job.payload)
    identity = key(job)
    results = {}
    cases = {
        "accepted": "accepted",
        "rejected": "rejected",
        "throttled": "retryable",
        "lost": "held",
    }
    if capability != "send":
        cases["confirmed"] = "confirmed"
    if capability == "receipt":
        cases.update(delayed="confirmed", mismatched="held")
    for case, expected in cases.items():
        adapter = Adapter(provider=factory(case))
        try:
            result = deliver(adapter, job)
        except Rejected:
            status = "rejected"
        except Retryable as exc:
            if exc.after != 30:
                raise AssertionError("Expected a 30-second provider delay") from None
            status = "retryable"
        except Uncertain:
            status = "held"
            if capability == "receipt":
                ref = adapter.receipt(job)
                if ref is NotImplemented:
                    raise AssertionError(
                        "Receipt provider must implement lookup_receipt"
                    )
                if case == "delayed":
                    if ref is not None:
                        raise AssertionError("Premature confirmation")
                    ref = adapter.receipt(job)
                if isinstance(ref, str):
                    status = "confirmed"
        else:
            status = (
                "confirmed"
                if result == "observed" and capability == "observed"
                else "accepted"
            )
        if job.payload != original or key(job) != identity:
            raise AssertionError("Dispatch mutated stored input")
        if status != expected:
            raise AssertionError(f"{case}: expected {expected}, observed {status}")
        results[case] = status
    return results


def verify_replay(factory, job):
    """Isolated fixture returns (adapter, count_effects) and loses its first reply."""
    adapter, count = factory()
    identity = key(job)
    original = deepcopy(job.payload)
    try:
        adapter.send(job, identity)
    except Uncertain:
        pass
    else:
        raise AssertionError("Expected lost acknowledgement")
    if count() != 1:
        raise AssertionError("Expected one effect before replay")
    adapter.send(job, identity)
    if count() != 1 or key(job) != identity or original != job.payload:
        raise AssertionError("Replay duplicated an effect or changed the request")

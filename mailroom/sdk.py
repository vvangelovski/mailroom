"""Provider API v1. No settings or optional providers required for import."""

from copy import deepcopy
from dataclasses import dataclass
from typing import Protocol

from .destinations import Policy, Rejected, Retryable, Uncertain, key

__all__ = [
    "Adapter",
    "Message",
    "Policy",
    "Provider",
    "Receipt",
    "Rejected",
    "Retryable",
    "Uncertain",
    "check_adapter",
]


@dataclass(frozen=True)
class Message:
    tenant: str
    account: str
    operation: str
    target: str
    payload: dict
    idempotency_key: str

    @classmethod
    def from_job(cls, job):
        return cls(
            job.plan.tenant,
            job.account,
            job.operation,
            job.target,
            deepcopy(job.payload),
            key(job),
        )


@dataclass(frozen=True)
class Receipt:
    """Positive provider evidence for a specific outbound identity."""

    idempotency_key: str
    reference: str


class Provider(Protocol):
    def deliver(self, message: Message) -> None: ...


class Adapter:
    """Turn a provider accepting plain messages into a registered worker adapter."""

    def __init__(self, *, provider: Provider):
        self.provider = provider

    def send(self, job, identity):
        message = Message.from_job(job)
        if identity != message.idempotency_key:
            raise Rejected("Mismatched delivery identity")
        result = self.provider.deliver(message)
        if result is not None:
            raise Uncertain(
                "Expected explicit exception or normal return without a value"
            )

    def receipt(self, job):
        """Optional delayed lookup. Missing or mismatched evidence stays held."""
        lookup = getattr(self.provider, "lookup_receipt", None)
        if lookup is None:
            return NotImplemented
        message = Message.from_job(job)
        receipt = lookup(message)
        if (
            isinstance(receipt, Receipt)
            and receipt.idempotency_key == message.idempotency_key
        ):
            from .preferences import validate

            validate(receipt.reference)
            return receipt.reference
        return None

    def observed(self, job):
        # Receipt providers wait for the audited sweep, even if a legacy
        # boolean probe is still present during migration.
        if callable(getattr(self.provider, "lookup_receipt", None)):
            return False
        probe = getattr(self.provider, "observed", None)
        return probe is not None and probe(Message.from_job(job)) is True


def check_adapter(factory, job):
    """Exercise a sandbox provider factory(scenario) through real dispatch logic."""
    from .destinations import deliver

    scenarios = {
        "accepted": None,
        "rejected": Rejected,
        "retryable": Retryable,
        "unknown": Uncertain,
        "confirmed": "observed",
    }
    for scenario, expected in scenarios.items():
        adapter = Adapter(provider=factory(scenario))
        try:
            result = deliver(adapter, job)
        except (Rejected, Retryable, Uncertain) as exc:
            result = type(exc)
        if result is Uncertain and scenario in ("unknown", "confirmed"):
            reference = adapter.receipt(job)
            if isinstance(reference, str):
                result = "observed"
        if result != expected:
            raise AssertionError(f"Wrong delivery outcome for {scenario}")

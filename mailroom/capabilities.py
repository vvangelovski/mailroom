"""Conservative adapter declarations. They never authorize automatic replay."""

from dataclasses import dataclass

from .destinations import resolve


@dataclass(frozen=True, slots=True)
class Capabilities:
    idempotency: str = "none"
    convergence_probe: bool = False
    receipt_lookup: bool = False
    authenticated_feedback: bool = False
    batch_size: int = 1
    retry_owner: str = "unspecified"

    def __post_init__(self):
        if (
            self.idempotency not in ("none", "time_limited", "receiver")
            or self.retry_owner not in ("mailroom", "unspecified")
            or type(self.batch_size) is not int
            or not 1 <= self.batch_size <= 10
            or type(self.convergence_probe) is not bool
            or type(self.receipt_lookup) is not bool
            or type(self.authenticated_feedback) is not bool
        ):
            raise ValueError("Invalid provider capabilities")


def describe(adapter):
    declared = getattr(adapter, "capabilities", None)
    if declared is None:
        provider = getattr(adapter, "provider", None)
        declared = getattr(provider, "capabilities", None)
        if declared is None:
            return Capabilities(
                receipt_lookup=callable(getattr(provider, "lookup_receipt", None))
            )
    if not isinstance(declared, Capabilities):
        raise TypeError("Expected Capabilities")
    return declared


def capabilities(tenant, account):
    return describe(resolve(tenant, account))

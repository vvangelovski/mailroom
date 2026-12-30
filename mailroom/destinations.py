"""The application supplies an exact (tenant, account) mapping. No implicit fallback."""

import hashlib
import json
from dataclasses import dataclass

from django.conf import settings
from django.utils.module_loading import import_string


class Rejected(Exception):
    """Permanent, definite failure."""


class Uncertain(Exception):
    """The service may have accepted the operation."""


class Retryable(Exception):
    """Only raise on definite rejection or before any write was attempted."""

    def __init__(self, message="", *, after=0):
        super().__init__(message)
        if type(after) is not int or not 0 <= after <= 31536000:
            raise ValueError("Use whole seconds up to one year")
        self.after = after


@dataclass(frozen=True)
class Policy:
    attempts: int = 5
    backoff: int = 5
    spacing: int = 0
    quota: int = 0
    period: int = 60
    failure_limit: int = 0
    cooldown: int = 60
    adaptive_max: int = 0

    def __post_init__(self):
        if any(
            type(v) is not int
            for v in (
                self.attempts,
                self.backoff,
                self.spacing,
                self.quota,
                self.period,
                self.failure_limit,
                self.cooldown,
                self.adaptive_max,
            )
        ) or not (
            1 <= self.attempts <= 10
            and 1 <= self.backoff <= 3600
            and 0 <= self.spacing <= 86400
            and 0 <= self.quota <= 1000000
            and 1 <= self.period <= 86400
            and 0 <= self.failure_limit <= 1000
            and 0 <= self.adaptive_max <= 86400
            and 1 <= self.cooldown <= 86400
        ):
            raise ValueError("Invalid delivery policy")


def key(job):
    identity = [
        job.plan.tenant,
        job.plan.source,
        job.plan.event_id,
        job.rule,
        job.account,
        job.operation,
        job.target,
    ]
    return hashlib.sha256(
        json.dumps(identity, separators=(",", ":")).encode()
    ).hexdigest()


def destination(job):
    return resolve(job.plan.tenant, job.account)


def resolve(tenant, account):
    try:
        resolver = getattr(settings, "MAILROOM_DESTINATION_RESOLVER", None)
        if resolver is None:
            config = settings.MAILROOM_DESTINATIONS[(tenant, account)]
        else:
            if isinstance(resolver, str):
                resolver = import_string(resolver)
            config = resolver(tenant, account)
            if not config:
                raise Rejected()
        adapter = config["adapter"]
        if isinstance(adapter, str):
            adapter = import_string(adapter)
        return adapter(**config.get("options", {}))
    except Exception as exc:
        raise Rejected("Missing or invalid destination") from exc


def dispatch(job):
    return deliver(destination(job), job)


def deliver(adapter, job):
    try:
        adapter.send(job, key(job))
    except (Uncertain, TimeoutError, ConnectionError):
        # A read may prove convergence. Failure to read must never authorize a resend.
        try:
            if getattr(adapter, "observed", lambda job: False)(job) is True:
                return "observed"
        except Exception:  # noqa: BLE001 - a failed probe cannot authorize retry
            raise Uncertain() from None
        raise Uncertain() from None


def policy(job):
    config = getattr(settings, "MAILROOM_DESTINATIONS", {}).get(
        (job.plan.tenant, job.account), {}
    )
    return Policy(**config.get("policy", {}))

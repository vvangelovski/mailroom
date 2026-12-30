from django.conf import settings
from django.core.checks import Error, register
from django.utils.module_loading import import_string

from .destinations import Policy, Rejected
from .preferences import validate


@register()
def configuration(app_configs=None, **kwargs):
    errors = []
    destinations = getattr(settings, "MAILROOM_DESTINATIONS", {})
    if not isinstance(destinations, dict):
        return [Error("Expected a destination mapping", id="mailroom.E001")]
    for key, entry in destinations.items():
        try:
            if not isinstance(key, tuple) or len(key) != 2:
                raise ValueError
            validate(*key)
            Policy(**entry.get("policy", {}))
            adapter = entry["adapter"]
            if isinstance(adapter, str):
                adapter = import_string(adapter)
            if not callable(adapter) or not isinstance(entry.get("options", {}), dict):
                raise TypeError
        except (ValueError, TypeError, KeyError, ImportError, AttributeError):
            errors.append(
                Error(
                    "Invalid tenant/account mapping, adapter or policy",
                    id="mailroom.E002",
                )
            )
    if getattr(settings, "EMAIL_BACKEND", None) == "mailroom.email.QueueBackend":
        config = getattr(settings, "MAILROOM_EMAIL", {})
        try:
            validate(*(config[k] for k in ("tenant", "account", "sender", "topic")))
            target = destinations[config["tenant"], config["account"]]
            from .controls import Controlled
            from .email import Resend

            transport = target["adapter"]
            if isinstance(transport, str):
                transport = import_string(transport)
            options = target.get("options", {})
            if transport is Resend:
                Resend(**options)
            elif transport is Controlled:
                Controlled(**options)
            elif options.get("backend") in (
                None,
                "mailroom.email.QueueBackend",
            ):
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError, ImportError, Rejected):
            errors.append(
                Error(
                    "Configure queue sender, topic and independent transport",
                    id="mailroom.E003",
                )
            )
    events = getattr(settings, "MAILROOM_EVENTS", {})
    try:
        for name, definition in events.items():
            validate(name)
            if (
                not all(
                    callable(definition[k]) for k in ("tenant", "identity", "snapshot")
                )
                or not definition["routes"]
            ):
                raise ValueError
            for account, factory in definition["routes"].items():
                validate(account)
                if not callable(factory):
                    raise TypeError
    except (AttributeError, KeyError, ValueError, TypeError):
        errors.append(
            Error(
                "Expected event identity, tenant, snapshot and route callables",
                id="mailroom.E004",
            )
        )
    return errors

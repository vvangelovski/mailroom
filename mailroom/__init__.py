"""Convenience API. Importing Mailroom does not configure Django."""


def deliver(*, event, instance, destinations, event_id=None):
    """Resolve a trusted application event definition and persist its routes."""
    from django.conf import settings

    from .planner import Route, enqueue
    from .preferences import validate

    validate(event)
    if not isinstance(destinations, (list, tuple)) or not destinations:
        raise ValueError("Expected destination names")
    validate(*destinations)
    if len(set(destinations)) != len(destinations):
        raise ValueError("Repeated destination")
    definition = settings.MAILROOM_EVENTS[event]
    tenant = definition["tenant"](instance)
    identity = definition["identity"](instance) if event_id is None else event_id
    names = sorted(destinations)
    factories = definition["routes"]
    if not set(names) <= factories.keys():
        raise ValueError("Unknown destination")

    def routes():
        for name in names:
            route = factories[name](instance)
            if not isinstance(route, Route) or route.account != name:
                raise ValueError("Unexpected destination")
            yield route

    return enqueue(
        tenant=tenant,
        source=event,
        event_id=identity,
        event={"snapshot": definition["snapshot"](instance), "destinations": names},
        routes=routes,
    )

"""Opt-in, bounded provider round trip. Run in a fresh process on a fresh stack."""

import argparse
import json
import secrets
from uuid import uuid4

import django
from django.conf import settings
from django.core.management import call_command

from mailroom.contrib.aws import SES, SQS, EventBridge, client, poll_ses


def readback(sqs, url, run, identity, bus=False):
    for _ in range(6):
        rows = sqs.receive_message(
            QueueUrl=url, WaitTimeSeconds=5, MaxNumberOfMessages=1
        ).get("Messages", [])
        if rows:
            (row,) = rows
            body = json.loads(row["Body"])
            detail = body["detail"] if bus else body
            if detail["payload"]["probe"] != run or detail["id"] != identity:
                raise RuntimeError("Foreign message, use an empty dedicated stack")
            sqs.delete_message(QueueUrl=url, ReceiptHandle=row["ReceiptHandle"])
            return
    raise RuntimeError("Missing queue evidence")


def probe(region, account, stack, sender, *, lose_reply=False):
    from mailroom.models import Feedback
    from mailroom.planner import Notification, Route, enqueue
    from mailroom.worker import work

    if client("sts", region).get_caller_identity()["Account"] != account:
        raise RuntimeError("Wrong account")
    (resource,) = client("cloudformation", region).describe_stacks(StackName=stack)[
        "Stacks"
    ]
    if (
        resource["Description"] != "Mailroom disposable provider verification v1"
        or resource["StackStatus"] != "CREATE_COMPLETE"
    ):
        raise RuntimeError("Use a fresh probe stack")
    outputs = {r["OutputKey"]: r["OutputValue"] for r in resource["Outputs"]}
    sqs = client("sqs", region)
    for name in ("Standard", "Fifo", "Sink", "Feedback"):
        attrs = sqs.get_queue_attributes(
            QueueUrl=outputs[name],
            AttributeNames=[
                "ApproximateNumberOfMessages",
                "ApproximateNumberOfMessagesNotVisible",
                "ApproximateNumberOfMessagesDelayed",
            ],
        )["Attributes"]
        if any(int(v) for v in attrs.values()):
            raise RuntimeError("Queue is occupied")
    run = uuid4().hex
    adapters = {
        "Standard": SQS(region=region, queue_url=outputs["Standard"], sdk=sqs),
        "Fifo": SQS(region=region, queue_url=outputs["Fifo"], group="probe", sdk=sqs),
        "Bus": EventBridge(
            region=region, bus_arn=outputs["Bus"], source="mailroom.probe"
        ),
        "SES": SES(
            region=region,
            sender=sender,
            configuration_set=outputs["Config"],
            render=lambda message: (
                "success@simulator.amazonses.com",
                "Mailroom probe",
                run,
            ),
        ),
    }
    discarded = False
    if lose_reply:
        send = adapters["SES"].send

        def drop_reply(job, identity):
            nonlocal discarded
            send(job, identity)
            discarded = True
            raise TimeoutError("Probe discarded provider reply")

        adapters["SES"].send = drop_reply

    settings.MAILROOM_DESTINATIONS = {
        ("probe", name): {"adapter": lambda a=adapter: a}
        for name, adapter in adapters.items()
    }
    routes = [
        Route("v1", name, "test", "fixture", {"probe": run})
        for name in ("Standard", "Fifo", "Bus")
    ]
    routes.append(
        Notification(
            "v1",
            "SES",
            "test",
            "simulator",
            {},
            channel="email",
            topic="probe",
            default_enabled=True,
        )
    )
    plan = enqueue(
        tenant="probe", source="live", event_id=run, event={}, routes=lambda: routes
    )
    counts = work(limit=4)
    if (
        counts.get("accepted") != (3 if lose_reply else 4)
        or discarded != lose_reply
        or (
            lose_reply
            and not plan.deliveries.filter(
                account="SES", state="unknown", attempts=1
            ).exists()
        )
    ):
        raise RuntimeError("Incomplete submission, investigate before another run")
    from mailroom.destinations import key

    keys = {job.account: key(job) for job in plan.deliveries.all()}
    for name in ("Standard", "Fifo", "Sink"):
        readback(
            sqs,
            outputs[name],
            run,
            keys["Bus" if name == "Sink" else name],
            name == "Sink",
        )
    for _ in range(12):
        if poll_ses(
            sqs=sqs,
            queue_url=outputs["Feedback"],
            topic_arn=outputs["Topic"],
            tenant="probe",
            account="SES",
            wait=5,
        ):
            if Feedback.objects.filter(
                kind="delivered", attempt__delivery__plan__event_id=run
            ).exists():
                job = plan.deliveries.get(account="SES")
                if (
                    job.state != "accepted"
                    or job.attempts != 1
                    or (
                        lose_reply
                        and job.attempt_set.get().resolved_by != "mailroom.feedback"
                    )
                ):
                    raise RuntimeError("SES receipt did not reconcile one attempt")
                print(
                    json.dumps(
                        {
                            "passed": True,
                            "readbacks": 3,
                            "ses_delivered": 1,
                            "recovered_lost_reply": discarded,
                        }
                    )
                )
                return
            break
    raise RuntimeError("No SES delivery evidence")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("region", "account", "stack", "sender"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--confirm-live", required=True, action="store_true")
    parser.add_argument("--lose-reply", action="store_true")
    args = parser.parse_args()
    settings.configure(
        SECRET_KEY=secrets.token_hex(32),
        INSTALLED_APPS=["mailroom"],
        USE_TZ=True,
        DATABASES={
            "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
        },
    )
    django.setup()
    call_command("migrate", verbosity=0)
    probe(
        args.region, args.account, args.stack, args.sender, lose_reply=args.lose_reply
    )

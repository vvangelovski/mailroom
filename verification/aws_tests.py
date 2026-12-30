"""Exercise real botocore models without credentials or networking."""

import json
from unittest.mock import Mock, patch
from uuid import uuid4

from botocore.stub import ANY, Stubber
from django.test import TransactionTestCase

from mailroom.contrib.aws import SES, SQS, EventBridge, client, poll_ses
from mailroom.models import Delivery, Feedback, Plan, PolicyEntry
from mailroom.sdk import Message, Rejected, Retryable, Uncertain
from mailroom.worker import work

REGION = "us-east-1"
QUEUE = "https://sqs.us-east-1.amazonaws.com/123456789012/demo.fifo"
BUS = "arn:aws:events:us-east-1:123456789012:event-bus/demo"


class AWS(TransactionTestCase):
    def setUp(self):
        self.messages = [
            Message("t", "a", "created", str(i), {}, str(i) * 64) for i in range(3)
        ]

    def test_fifo(self):
        adapter = SQS(region=REGION, queue_url=QUEUE, group="demo")
        self.assertEqual(adapter.sdk.meta.config.retries["total_max_attempts"], 1)
        with Stubber(adapter.sdk) as stub:
            stub.add_response(
                "send_message_batch",
                {
                    "Successful": [
                        {"Id": "2", "MessageId": "id", "MD5OfMessageBody": "hash"}
                    ],
                    "Failed": [
                        {"Id": "1", "SenderFault": False, "Code": "RequestThrottled"},
                        {
                            "Id": "0",
                            "SenderFault": True,
                            "Code": "InvalidMessageContents",
                        },
                    ],
                },
                {
                    "QueueUrl": QUEUE,
                    "Entries": [
                        {
                            "Id": str(i),
                            "MessageGroupId": "demo",
                            "MessageDeduplicationId": m.idempotency_key,
                            "MessageBody": ANY,
                        }
                        for i, m in enumerate(self.messages)
                    ],
                },
            )
            a, b, c = adapter.send_batch(self.messages)
            self.assertIsInstance(a, Rejected)
            self.assertIsInstance(b, Retryable)
            self.assertIsNone(c)

    def test_standard_missing(self):
        adapter = SQS(region=REGION, queue_url=QUEUE[:-5])
        self.assertEqual(adapter.capabilities.idempotency, "none")
        with Stubber(adapter.sdk) as stub:
            stub.add_response(
                "send_message_batch",
                {"Successful": [], "Failed": []},
                {"QueueUrl": QUEUE[:-5], "Entries": [{"Id": "0", "MessageBody": ANY}]},
            )
            self.assertIsInstance(adapter.send_batch(self.messages[:1])[0], Uncertain)

    def test_bus(self):
        adapter = EventBridge(region=REGION, bus_arn=BUS, source="demo")
        with Stubber(adapter.sdk) as stub:
            stub.add_response("describe_event_bus", {"Arn": BUS})
            stub.add_response(
                "put_events",
                {
                    "FailedEntryCount": 2,
                    "Entries": [
                        {"EventId": "id"},
                        {"ErrorCode": "ThrottlingException"},
                        {"ErrorCode": "InternalFailure"},
                    ],
                },
            )
            a, b, c = adapter.send_batch(self.messages)
            self.assertIsNone(a)
            self.assertIsInstance(b, Retryable)
            self.assertIsInstance(c, Uncertain)
            stub.add_response("describe_event_bus", {"Arn": BUS + "other"})
            with self.assertRaises(Rejected):
                adapter.send_batch(self.messages)

    def test_feedback(self):
        plan = Plan.objects.create(tenant="t", source="s", event_id="1")
        job = Delivery.objects.create(
            plan=plan,
            account="a",
            operation="email",
            target="person",
            payload={},
            channel="email",
            topic="news",
            default_enabled=True,
        )
        address = "success@simulator.amazonses.com"
        sdk = client("sesv2", REGION)
        tags = {}

        def capture(params, **kwargs):
            tags.update({t["Name"]: [t["Value"]] for t in params["EmailTags"]})

        sdk.meta.events.register("before-parameter-build.sesv2.SendEmail", capture)
        adapter = SES(
            region=REGION,
            sender="sender@example.com",
            configuration_set="demo",
            render=lambda m: (address, "subject", "text"),
            sdk=sdk,
        )
        with (
            Stubber(sdk) as stub,
            self.settings(
                MAILROOM_DESTINATIONS={("t", "a"): {"adapter": lambda: adapter}}
            ),
        ):
            stub.add_response("send_email", {})
            self.assertEqual(work()["unknown"], 1)
            stub.assert_no_pending_responses()
        self.assertIn("mr_proof", tags)
        queue = Mock()
        event = {
            "eventType": "Delivery",
            "mail": {"destination": [address], "tags": tags},
            "delivery": {"recipients": [address]},
        }

        first_id = str(uuid4())

        def poll(account="a", mid=first_id):
            body = {
                "Type": "Notification",
                "TopicArn": "topic",
                "MessageId": mid,
                "Message": json.dumps(event),
            }
            queue.receive_message.return_value = {
                "Messages": [{"Body": json.dumps(body), "ReceiptHandle": "r"}]
            }
            return poll_ses(
                sqs=queue, queue_url="q", topic_arn="topic", tenant="t", account=account
            )

        with self.assertRaises(ValueError):
            poll("wrong")
        queue.delete_message.assert_not_called()
        poll()
        poll()
        job.refresh_from_db()
        self.assertEqual(job.state, "accepted")
        self.assertEqual(Feedback.objects.count(), 1)
        event.update(
            eventType="Bounce",
            bounce={
                "bounceType": "Permanent",
                "bouncedRecipients": [{"emailAddress": address}],
            },
        )
        poll(mid=str(uuid4()))
        self.assertTrue(PolicyEntry.objects.get().active)

    def test_disposable_probe(self):
        self.run_probe(False)

    def test_discarded_probe_reply(self):
        self.run_probe(True)

    def run_probe(self, lose_reply):
        from verification.aws_probe import probe

        clients = {
            s: Mock() for s in ("sts", "cloudformation", "sqs", "events", "sesv2")
        }
        clients["sts"].get_caller_identity.return_value = {"Account": "123"}
        outputs = {
            "Standard": QUEUE[:-5],
            "Fifo": QUEUE,
            "Bus": BUS,
            "Config": "config",
            "Topic": "topic",
            "Sink": "sink",
            "Feedback": "feedback",
        }
        clients["cloudformation"].describe_stacks.return_value = {
            "Stacks": [
                {
                    "Description": "Mailroom disposable provider verification v1",
                    "StackStatus": "CREATE_COMPLETE",
                    "Outputs": [
                        {"OutputKey": k, "OutputValue": v} for k, v in outputs.items()
                    ],
                }
            ]
        }
        queue = clients["sqs"]
        queue.get_queue_attributes.return_value = {
            "Attributes": {"ApproximateNumberOfMessages": "0"}
        }
        bodies = {}

        def send(QueueUrl, Entries):
            bodies[QueueUrl] = Entries[0]["MessageBody"]
            return {"Successful": [{"Id": "0", "MessageId": "success"}]}

        def publish(Entries):
            bodies["sink"] = json.dumps({"detail": json.loads(Entries[0]["Detail"])})
            return {"FailedEntryCount": 0, "Entries": [{"EventId": "ok"}]}

        def email(**kw):
            addresses = kw["Destination"]["ToAddresses"]
            self.assertEqual(addresses, ["success@simulator.amazonses.com"])
            tags = {t["Name"]: [t["Value"]] for t in kw["EmailTags"]}
            event = {
                "eventType": "Delivery",
                "mail": {"destination": addresses, "tags": tags},
                "delivery": {"recipients": addresses},
            }
            bodies["feedback"] = json.dumps(
                {
                    "Type": "Notification",
                    "TopicArn": "topic",
                    "MessageId": str(uuid4()),
                    "Message": json.dumps(event),
                }
            )
            return {"MessageId": "ok"}

        queue.send_message_batch.side_effect = send
        queue.receive_message.side_effect = lambda QueueUrl, **kw: {
            "Messages": [{"Body": bodies[QueueUrl], "ReceiptHandle": "h"}]
        }
        clients["events"].describe_event_bus.return_value = {"Arn": BUS}
        clients["events"].put_events.side_effect = publish
        clients["sesv2"].send_email.side_effect = email

        def factory(service, region):
            return clients[service]

        with (
            self.settings(MAILROOM_DESTINATIONS={}),
            patch("verification.aws_probe.client", factory),
            patch("mailroom.contrib.aws.client", factory),
        ):
            with self.assertRaises(RuntimeError):
                probe(REGION, "wrong", "probe", "sender@example.com")
            probe(REGION, "123", "probe", "sender@example.com", lose_reply=lose_reply)
        self.assertEqual(queue.delete_message.call_count, 4)
        self.assertEqual(queue.send_message_batch.call_count, 2)
        self.assertEqual(clients["sesv2"].send_email.call_count, 1)

    def test_documented_settings_and_poll(self):
        import re
        from pathlib import Path

        from mailroom.capabilities import capabilities

        guide = Path(__file__).resolve().parents[1] / "docs" / "aws.md"
        config, poll = re.findall(
            r"```python\n(.*?)\n```", guide.read_text(), re.DOTALL
        )
        namespace = {}
        with patch("mailroom.contrib.aws.client") as make:
            make.return_value.receive_message.return_value = {}
            exec(config, namespace)  # noqa: S102 - checked-in examples under test
            with self.settings(
                MAILROOM_DESTINATIONS=namespace["MAILROOM_DESTINATIONS"]
            ):
                self.assertEqual(
                    capabilities("north", "dispatch").idempotency, "time_limited"
                )
                self.assertEqual(capabilities("north", "approvals").batch_size, 10)
                self.assertTrue(
                    capabilities("north", "reminders").authenticated_feedback
                )
            exec(poll, namespace)  # noqa: S102 - checked-in examples under test
            self.assertFalse(namespace["consumed"])

    def test_invalid_results(self):
        sdk = Mock()
        adapter = EventBridge(region=REGION, bus_arn=BUS, source="demo", sdk=sdk)
        sdk.describe_event_bus.return_value = {"Arn": BUS}
        sdk.put_events.return_value = {
            "FailedEntryCount": 0,
            "Entries": [{"ErrorCode": "ThrottlingException"}],
        }
        with self.assertRaises(Uncertain):
            adapter.send_batch(self.messages[:1])
        queue = SQS(region=REGION, queue_url=QUEUE, group="team", sdk=sdk)
        sdk.send_message_batch.return_value = {
            "Successful": [{"Id": "0", "MessageId": "a"}],
            "Failed": [{"Id": "0", "Code": "RequestThrottled"}],
        }
        with self.assertRaises(Uncertain):
            queue.send_batch(self.messages[:1])
        sdk.send_message_batch.side_effect = TimeoutError
        with self.assertRaises(Uncertain):
            queue.send_batch(self.messages[:1])
        self.assertEqual(sdk.send_message_batch.call_count, 2)

    def test_probe_does_not_delete_another_delivery(self):
        from verification.aws_probe import readback

        sqs = Mock()
        sqs.receive_message.return_value = {
            "Messages": [
                {
                    "ReceiptHandle": "sample",
                    "Body": json.dumps({"id": "other", "payload": {"probe": "run"}}),
                }
            ]
        }
        with self.assertRaises(RuntimeError):
            readback(sqs, "queue", "run", "expected")
        sqs.delete_message.assert_not_called()

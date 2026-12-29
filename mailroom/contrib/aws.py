"""Optional boto3 destinations. Configuration and clients belong to the application."""

import json
from hmac import compare_digest
from uuid import UUID

from django.core.validators import validate_email
from django.utils.crypto import salted_hmac

from mailroom.capabilities import Capabilities
from mailroom.sdk import Message, Rejected, Retryable, Uncertain


def client(service, region):
    import boto3
    from botocore.config import Config

    return boto3.client(
        service,
        region_name=region,
        config=Config(
            connect_timeout=3,
            read_timeout=10,
            retries={"mode": "standard", "total_max_attempts": 1},
        ),
    )


def _error(code):
    if code in (
        "ThrottlingException",
        "RequestThrottled",
        "TooManyRequestsException",
        "KmsThrottled",
    ):
        return Retryable(after=5)
    if code in (
        "AccessDeniedException",
        "InvalidMessageContents",
        "MessageRejected",
        "MalformedDetail",
        "NotAuthorizedForSourceException",
        "NotAuthorizedForDetailTypeException",
        "BadRequestException",
        "InvalidParameterValue",
    ):
        return Rejected()
    return Uncertain()


def _write(method, **kwargs):
    try:
        return method(**kwargs)
    except Exception as exc:  # noqa: BLE001 - hold unknown SDK failures
        response = getattr(exc, "response", {})
        if response.get("ResponseMetadata", {}).get("RetryAttempts") == 0:
            raise _error(response.get("Error", {}).get("Code")) from None
        raise Uncertain() from None


def _body(message):
    return json.dumps(
        {
            "id": message.idempotency_key,
            "operation": message.operation,
            "target": message.target,
            "payload": message.payload,
        },
        separators=(",", ":"),
        allow_nan=False,
    )


class _Batch:
    capabilities = Capabilities(batch_size=10, retry_owner="mailroom")

    def send(self, job, identity):
        if job.channel or job.topic:
            raise Rejected()
        (result,) = self.send_batch([Message.from_job(job)])
        if result is not None:
            raise result


class SQS(_Batch):
    def __init__(self, *, region, queue_url, group=None, sdk=None):
        if queue_url.endswith(".fifo") != bool(group):
            raise ValueError("FIFO requires a group, standard queues omit it")
        self.url, self.group = queue_url, group
        self.sdk = sdk or client("sqs", region)
        if group:
            self.capabilities = Capabilities(
                idempotency="time_limited", batch_size=10, retry_owner="mailroom"
            )

    def send_batch(self, messages):
        entries = []
        for i, m in enumerate(messages):
            entry = {"Id": str(i), "MessageBody": _body(m)}
            if self.group:
                entry.update(
                    MessageGroupId=self.group, MessageDeduplicationId=m.idempotency_key
                )
            entries.append(entry)
        try:
            response = _write(
                self.sdk.send_message_batch, QueueUrl=self.url, Entries=entries
            )
        except (Rejected, Retryable) as exc:
            return [exc] * len(entries)
        results = {}
        for section in ("Successful", "Failed"):
            for row in response.get(section, []):
                key = row["Id"]
                if key in results or key not in {e["Id"] for e in entries}:
                    raise Uncertain()
                if section == "Successful":
                    results[key] = (
                        None
                        if row.get("MessageId") and not row.get("Code")
                        else Uncertain()
                    )
                else:
                    results[key] = (
                        _error(row.get("Code"))
                        if not row.get("MessageId")
                        else Uncertain()
                    )
        return [results.get(e["Id"], Uncertain()) for e in entries]


class EventBridge(_Batch):
    def __init__(self, *, region, bus_arn, source, sdk=None):
        self.bus, self.source = bus_arn, source
        self.sdk = sdk or client("events", region)

    def send_batch(self, messages):
        if self.sdk.describe_event_bus(Name=self.bus).get("Arn") != self.bus:
            raise Rejected()
        entries = [
            {
                "Source": self.source,
                "DetailType": m.operation,
                "Detail": _body(m),
                "EventBusName": self.bus,
            }
            for m in messages
        ]
        try:
            result = _write(self.sdk.put_events, Entries=entries)
        except (Rejected, Retryable) as exc:
            return [exc] * len(entries)
        rows = result["Entries"]
        if len(rows) != len(entries) or result["FailedEntryCount"] != sum(
            "ErrorCode" in r for r in rows
        ):
            raise Uncertain()
        outcomes = []
        for row in rows:
            if row.get("EventId") and "ErrorCode" not in row:
                outcomes.append(None)
            elif "EventId" not in row:
                outcomes.append(_error(row.get("ErrorCode")))
            else:
                outcomes.append(Uncertain())
        return outcomes


def _proof(tenant, account, token, address):
    return salted_hmac(
        "mailroom.ses.v1",
        json.dumps([tenant, account, str(token), address]),
        algorithm="sha256",
    ).hexdigest()


class SES:
    capabilities = Capabilities(authenticated_feedback=True, retry_owner="mailroom")

    def __init__(self, *, region, sender, configuration_set, render, sdk=None):
        validate_email(sender)
        self.sender, self.config, self.render = sender, configuration_set, render
        self.sdk = sdk or client("sesv2", region)

    def send(self, job, identity):
        if job.channel != "email" or not job.topic or not job.lease:
            raise Rejected()
        address, subject, text = self.render(Message.from_job(job))
        validate_email(address)
        proof = _proof(job.plan.tenant, job.account, job.lease, address)
        response = _write(
            self.sdk.send_email,
            FromEmailAddress=self.sender,
            Destination={"ToAddresses": [address]},
            ConfigurationSetName=self.config,
            EmailTags=[
                {"Name": "mr_attempt", "Value": str(job.lease)},
                {"Name": "mr_proof", "Value": proof},
            ],
            Content={
                "Simple": {
                    "Subject": {"Data": subject},
                    "Body": {"Text": {"Data": text}},
                }
            },
        )
        if not response.get("MessageId"):
            raise Uncertain()


def poll_ses(*, sqs, queue_url, topic_arn, tenant, account, wait=0):
    """Read one message from an IAM-isolated SNS subscription, never arbitrary HTTP."""
    from django.db import transaction

    from mailroom.feedback import _record

    if not transaction.get_autocommit():
        raise RuntimeError("Poll outside transactions")
    rows = sqs.receive_message(
        QueueUrl=queue_url, MaxNumberOfMessages=1, WaitTimeSeconds=wait
    ).get("Messages", [])
    if not rows:
        return False
    (row,) = rows
    envelope = json.loads(row["Body"])
    if envelope["Type"] != "Notification" or envelope["TopicArn"] != topic_arn:
        raise ValueError("Unexpected SNS source")
    event = json.loads(envelope["Message"])
    mail = event["mail"]
    (address,) = mail["destination"]
    (token,) = mail["tags"]["mr_attempt"]
    token = UUID(token)
    (proof,) = mail["tags"]["mr_proof"]
    if not compare_digest(proof, _proof(tenant, account, token, address)):
        raise ValueError("Invalid correlation")
    name = event["eventType"]
    if name == "Bounce":
        section = event["bounce"]
        recipients = [r["emailAddress"] for r in section["bouncedRecipients"]]
        kind = "hard_bounce" if section["bounceType"] == "Permanent" else "soft_bounce"
    elif name == "Complaint":
        recipients = [
            r["emailAddress"] for r in event["complaint"]["complainedRecipients"]
        ]
        kind = "complaint"
    elif name == "Delivery":
        recipients = event["delivery"]["recipients"]
        kind = "delivered"
    elif name == "Send":
        recipients = [address]
        kind = "accepted"
    else:
        raise ValueError("Unsupported SES event")
    if recipients != [address]:
        raise ValueError("Recipient mismatch")
    _record(
        tenant,
        account,
        "ses:" + str(UUID(envelope["MessageId"])),
        token,
        kind,
        allow_early=True,
    )
    sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=row["ReceiptHandle"])
    return True

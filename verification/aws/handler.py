"""Appended to verification/relay.py as index.py by build.py."""

import json
import os
from base64 import b64decode
from io import BytesIO
from time import time

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from verification.relay import Inbox


class DynamoInbox(Inbox):
    def __init__(self):
        super().__init__(
            os.environ["POSTMARK_CALLBACK_PASSWORD"], os.environ["VERIFY_CALLBACK_KEY"]
        )
        self.db = boto3.client("dynamodb")
        self.slot = {
            "TableName": os.environ["TABLE"],
            "Key": {"slot": {"S": "sandbox"}},
        }

    def exchange(self, method, token, event):
        now = int(time())
        attempt = {"S": token}
        if method == "GET":
            row = self.db.get_item(**self.slot, ConsistentRead=True).get("Item", {})
            if row.get("attempt") != attempt or int(row["deadline"]["N"]) <= now:
                return 404, None
            if "evidence" not in row:
                return 204, None
            return 200, json.loads(row["evidence"]["S"])

        values = {":now": {"N": str(now)}, ":token": attempt}
        condition = "attempt = :token AND deadline > :now"
        try:
            if method == "PUT":
                values[":end"] = {"N": str(now + self.ttl)}
                self.db.update_item(
                    **self.slot,
                    UpdateExpression="SET attempt = :token, deadline = :end REMOVE evidence",
                    ConditionExpression="attribute_not_exists(slot) OR deadline <= :now",
                    ExpressionAttributeValues=values,
                )
                return 201, None
            if method == "DELETE":
                self.db.delete_item(
                    **self.slot,
                    ConditionExpression=condition,
                    ExpressionAttributeValues=values,
                )
                return 204, None
            if not all(
                isinstance(v, str) and v
                for v in (event["Recipient"], event["Metadata"]["mr_proof"])
            ):
                return 400, None
            values[":data"] = {"S": json.dumps(event, sort_keys=True)}
            self.db.update_item(
                **self.slot,
                UpdateExpression="SET evidence = :data",
                ConditionExpression=condition
                + " AND (attribute_not_exists(evidence) OR evidence = :data)",
                ExpressionAttributeValues=values,
                ReturnValuesOnConditionCheckFailure="ALL_OLD",
            )
            return 200, None
        except self.db.exceptions.ConditionalCheckFailedException as exc:
            if method == "DELETE":
                return 404, None
            if method == "POST":
                # Inspect the atomic failure snapshot, never a later reservation.
                old = exc.response.get("Item", {})
                if old.get("attempt") != attempt or int(old["deadline"]["N"]) <= now:
                    return 200, None
            return 409, None


inbox = DynamoInbox()


def handler(event, context):
    headers = {"cache-control": "no-store", "content-type": "application/json"}
    try:
        incoming = {k.lower(): v for k, v in event["headers"].items()}
        raw = event.get("body") or ""
        if len(raw) > 87384:
            return {"statusCode": 413, "headers": headers, "body": ""}
        body = (
            b64decode(raw, validate=True)
            if event.get("isBase64Encoded")
            else raw.encode()
        )
        status, result = inbox.dispatch(
            {
                "REQUEST_METHOD": event["requestContext"]["http"]["method"],
                "PATH_INFO": event["rawPath"],
                "HTTP_AUTHORIZATION": incoming.get("authorization", ""),
                "HTTP_X_ATTEMPT": incoming.get("x-attempt", ""),
                "CONTENT_LENGTH": str(len(body)),
                "wsgi.input": BytesIO(body),
            }
        )
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        status, result = 400, None
    except (BotoCoreError, ClientError):
        status, result = 503, None
    return {
        "statusCode": status,
        "headers": headers,
        "body": json.dumps(result) if result else "",
    }

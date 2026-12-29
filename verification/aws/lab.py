"""Exercise the actual CloudFormation inline source with Moto and synthetic inspections."""

import json
import os
from base64 import b64encode
from textwrap import dedent
from unittest.mock import patch
from uuid import uuid4

import boto3
import requests
from django.test import SimpleTestCase
from moto import mock_aws

from verification import recovery_tests

from .build import ROOT, render


class LambdaSimulation(recovery_tests.Simulation):
    def __init__(self, case):
        super().__init__()
        case.enterContext(
            patch.dict(
                os.environ,
                {
                    "AWS_DEFAULT_REGION": "eu-west-1",
                    "TABLE": "sandbox",
                    "POSTMARK_CALLBACK_PASSWORD": "b" * 40,
                    "VERIFY_CALLBACK_KEY": recovery_tests.ENV["VERIFY_CALLBACK_KEY"],
                },
            )
        )
        case.enterContext(mock_aws())
        boto3.client("dynamodb").create_table(
            TableName="sandbox",
            KeySchema=[{"AttributeName": "slot", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "slot", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        stack = (ROOT / "mailroom-relay.yaml").read_text()
        case.assertEqual(stack, render())
        self.code = compile(
            dedent(stack.split("ZipFile: |\n")[1].split("\n  Endpoint:")[0]),
            "index.py",
            "exec",
        )
        self.restart()

    def restart(self):
        self.module = {}
        exec(self.code, self.module)  # noqa: S102 - checked against local sources above
        self.relay = self.module["inbox"]

    def invoke(self, path, method, auth, event=None, token=""):
        result = self.module["handler"](
            {
                "rawPath": path,
                "requestContext": {"http": {"method": method}},
                "headers": {"authorization": auth.decode(), "x-attempt": token},
                "body": b64encode(json.dumps(event).encode()).decode() if event else "",
                "isBase64Encoded": True,
            },
            None,
        )
        response = requests.Response()
        response.status_code = result["statusCode"]
        response._content = result["body"].encode()
        response._content_consumed = True
        return response


class LambdaRecovery(recovery_tests.RecoveryLab):
    def service(self):
        return LambdaSimulation(self)


class Contract(SimpleTestCase):
    def test_slot(self):
        s = LambdaSimulation(self)
        token, other = str(uuid4()), str(uuid4())

        def control(method, key=token):
            return s.invoke("/attempt", method, s.relay.bearer, token=key)

        event = {
            "RecordType": "Delivery",
            "MessageID": str(uuid4()),
            "Recipient": "sandbox@example.org",
            "Metadata": {"mr_attempt": token, "mr_proof": "proof"},
        }

        def send():
            return s.invoke("/delivery", "POST", s.relay.basic, event).status_code

        self.assertEqual(s.invoke("/attempt", "GET", s.relay.basic).status_code, 403)
        self.assertEqual(s.invoke("/delivery", "POST", s.relay.bearer).status_code, 403)
        self.assertEqual(send(), 200)
        self.assertEqual(control("PUT").status_code, 201)
        self.assertEqual(control("PUT", other).status_code, 409)
        self.assertEqual(control("DELETE", other).status_code, 404)
        self.assertEqual(control("GET").status_code, 204)
        self.assertEqual(send(), 200)
        s.restart()
        self.assertEqual(send(), 200)
        self.assertEqual(control("GET").json(), event)
        original = event["MessageID"]
        event["MessageID"] = str(uuid4())
        self.assertEqual(send(), 409)
        self.assertEqual(control("GET").json()["MessageID"], original)
        future = s.module["time"]() + 241
        s.module["time"] = lambda: future
        self.assertEqual(control("GET").status_code, 404)
        self.assertEqual(control("PUT", other).status_code, 201)
        self.assertEqual(send(), 200)
        self.assertEqual(control("GET", other).status_code, 204)
        self.assertEqual(control("DELETE", other).status_code, 204)
        self.assertEqual(s.relay.db.scan(TableName="sandbox")["Count"], 0)

    def test_bad_input_and_storage_failure(self):
        from botocore.exceptions import EndpointConnectionError

        s = LambdaSimulation(self)
        token = str(uuid4())
        self.assertEqual(
            s.invoke(
                "/delivery", "POST", s.relay.basic, {"RecordType": "Delivery"}
            ).status_code,
            200,
        )
        self.assertEqual(
            s.invoke(
                "/delivery",
                "POST",
                s.relay.basic,
                {"RecordType": "Delivery", "extra": "x" * 65536},
            ).status_code,
            413,
        )
        self.assertEqual(
            s.invoke("/attempt", "GET", s.relay.bearer, token="invalid").status_code,
            400,
        )
        with patch.object(
            s.relay.db,
            "get_item",
            side_effect=EndpointConnectionError(endpoint_url="private"),
        ):
            response = s.invoke("/attempt", "GET", s.relay.bearer, token=token)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.content, b"")

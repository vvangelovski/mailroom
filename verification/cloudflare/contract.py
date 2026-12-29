"""Black-box tests against workerd, never the Cloudflare account."""

import json
from base64 import b64encode
from unittest import TestCase, main
from uuid import uuid4

from bridge import Runtime

BASIC = "Basic " + b64encode(("postmark:" + "b" * 40).encode()).decode()
READER = "Bearer " + "a" * 40


def control(method, token, auth=READER):
    return {
        "path": "/attempt",
        "method": method,
        "headers": {"Authorization": auth, "X-Attempt": token},
    }


def callback(data, auth=BASIC):
    return {
        "path": "/delivery",
        "method": "POST",
        "headers": {"Authorization": auth},
        "body": json.dumps(data),
    }


class Contract(TestCase):
    def setUp(self):
        self.runtime = self.enterContext(Runtime())
        self.token = str(uuid4())
        self.event = {
            "RecordType": "Delivery",
            "Recipient": "inspection@example.org",
            "Metadata": {"mr_attempt": self.token, "mr_proof": "c" * 64},
            "MessageID": str(uuid4()),
        }

    def check(self, request, status):
        reply = self.runtime.exchange(request)[0]
        self.assertEqual(reply["status"], status)
        return reply["body"]

    def test_scope(self):
        self.check(control("PUT", self.token, BASIC), 403)
        self.check(control("GET", "bogus"), 400)
        self.check(callback(self.event, READER), 403)
        self.check(callback(dict(self.event, RecordType="Bounce")), 400)
        self.check(callback(dict(self.event, MessageID="x" * 65536)), 413)
        self.check(callback({"RecordType": "Delivery"}), 200)
        self.check(control("PUT", self.token), 201)
        other = str(uuid4())
        self.check(control("DELETE", other), 404)
        self.check(
            callback(
                dict(
                    self.event, Metadata=dict(self.event["Metadata"], mr_attempt=other)
                )
            ),
            200,
        )
        self.check(control("GET", self.token), 204)
        for _ in range(2):
            self.check(callback(dict(self.event, Extra="discard")), 200)
        self.check(callback(dict(self.event, MessageID=other)), 409)
        self.assertEqual(
            json.loads(self.check(control("GET", self.token), 200)), self.event
        )
        self.check(control("DELETE", self.token), 204)
        self.check(callback(self.event), 200)
        self.check(control("GET", self.token), 404)

    def test_expiry(self):
        self.check(control("PUT", self.token), 201)
        self.check(callback(self.event), 200)
        self.check({"path": "exerciseExpiry"}, 204)
        self.check(control("GET", self.token), 404)
        self.check(control("PUT", str(uuid4())), 201)

    def test_races(self):
        put = control("PUT", self.token)
        results = self.runtime.exchange(put, put)
        self.assertCountEqual([r["status"] for r in results], [201, 409])
        events = [self.event, dict(self.event, MessageID=str(uuid4()))]
        results = self.runtime.exchange(*map(callback, events))
        statuses = [r["status"] for r in results]
        self.assertCountEqual(statuses, [200, 409])
        self.assertEqual(
            json.loads(self.check(control("GET", self.token), 200)),
            events[statuses.index(200)],
        )


if __name__ == "__main__":
    main()

"""Built-in destinations. Network endpoints and template names come from settings."""

import hashlib
import hmac
import http.client
import json
import logging
import time
from email.utils import parsedate_to_datetime
from math import ceil
from urllib.parse import urlsplit

from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.template.loader import render_to_string

from .capabilities import Capabilities
from .destinations import Rejected, Retryable, Uncertain
from .smtp import send_email


class Debug:
    capabilities = Capabilities(retry_owner="mailroom")

    def send(self, job, key):
        logging.getLogger("mailroom.debug").info(
            "Dry run delivery=%s key=%s", job.pk, key
        )


class Email:
    def __init__(
        self,
        *,
        recipient,
        subject,
        text,
        html=None,
        from_email=None,
        feedback=False,
        postmark_source=None,
    ):
        self.capabilities = Capabilities(
            authenticated_feedback=bool(postmark_source or feedback)
        )
        self.postmark_source = postmark_source
        self.feedback = feedback
        self.recipient = recipient
        self.subject = subject
        self.text = text
        self.html = html
        self.sender = from_email

    def send(self, job, key):
        try:
            address = self.recipient(job.plan.tenant, job.target)
            validate_email(address)
            message = EmailMultiAlternatives(
                self.subject,
                render_to_string(self.text, job.payload),
                self.sender,
                [address],
                headers={"X-Mailroom-Key": key},
            )
            if self.postmark_source is not None:
                from .contrib.postmark import metadata

                message.metadata = metadata(self.postmark_source, job, address)
            if self.feedback is True:
                message.extra_headers["X-Mailroom-Attempt"] = str(job.lease)
            if self.html:
                message.attach_alternative(
                    render_to_string(self.html, job.payload), "text/html"
                )
        except Exception as exc:
            raise Rejected() from exc
        send_email(message)


def request(url, method, headers, body, timeout):
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.fragment
        or not 0 < timeout <= 10
    ):
        raise Rejected()
    connection = http.client.HTTPSConnection(
        parts.hostname, parts.port, timeout=timeout
    )
    try:
        path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        status = response.status
        if status == 429:
            value = response.getheader("Retry-After", "").strip()
            try:
                wait = (
                    int(value)
                    if value.isascii() and value.isdigit()
                    else ceil(parsedate_to_datetime(value).timestamp() - time.time())
                )
            except (ValueError, TypeError, OverflowError, OSError):
                wait = 60
            if wait > 86400 * 365:
                raise Rejected()
            raise Retryable(after=max(1, wait))
        if 400 <= status < 500 and status not in (408, 409):
            raise Rejected()
        if not 200 <= status < 300:
            raise Uncertain()
        return response.read(1048577)
    except (OSError, http.client.HTTPException) as exc:
        raise Uncertain() from exc
    finally:
        connection.close()


class Webhook:
    capabilities = Capabilities(retry_owner="mailroom")

    def __init__(self, *, url, secret, headers=None, timeout=5):
        self.url = url
        self.secret = secret
        self.headers = headers or {}
        self.timeout = timeout
        if not secret or any(
            not k.lower().startswith("x-") or k.lower().startswith("x-mailroom-")
            for k in self.headers
        ):
            raise Rejected()

    def send(self, job, key):
        body = json.dumps(job.payload, allow_nan=False, separators=(",", ":")).encode()
        stamp = str(int(time.time()))
        signature = hmac.new(
            self.secret.encode(), f"{stamp}.{key}.".encode() + body, hashlib.sha256
        ).hexdigest()
        request(
            self.url,
            "POST",
            {
                **self.headers,
                "Content-Type": "application/json",
                "Idempotency-Key": key,
                "X-Mailroom-Timestamp": stamp,
                "X-Mailroom-Signature": "sha256=" + signature,
            },
            body,
            self.timeout,
        )


class HubSpot:
    """Single-contact projection with application-owned revision and unique ID."""

    capabilities = Capabilities(retry_owner="mailroom", convergence_probe=True)

    base = "https://api.hubapi.com/crm/objects/2026-09/contacts/batch/"

    def __init__(self, *, token, identity, revision, properties, timeout=5):
        self.identity = identity
        self.revision = revision
        self.allowed = set(properties)
        self.timeout = timeout
        self.headers = {
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        }
        if (
            not token
            or identity == "email"
            or identity == revision
            or self.allowed.intersection({identity, revision})
        ):
            raise Rejected()

    def _data(self, job):
        revision = job.payload.get("revision")
        values = job.payload.get("properties")
        if (
            job.operation != "upsert"
            or type(revision) is not int
            or revision < 1
            or not isinstance(values, dict)
            or not values
            or not values.keys() <= self.allowed
            or not all(isinstance(v, str) for v in values.values())
        ):
            raise Rejected()
        identifier = json.dumps([job.plan.tenant, job.target], separators=(",", ":"))
        return identifier, {**values, self.revision: str(revision)}

    def _post(self, action, data):
        raw = request(
            self.base + action,
            "POST",
            self.headers,
            json.dumps(data).encode(),
            self.timeout,
        )
        try:
            result = json.loads(raw)
            if (
                action == "read"
                and result.get("status") == "COMPLETE"
                and result.get("results") == []
                and [err.get("category") for err in result.get("errors", [])]
                == ["OBJECT_NOT_FOUND"]
            ):
                return []
            if (
                result["status"] != "COMPLETE"
                or result.get("errors")
                or result.get("numErrors")
            ):
                raise Uncertain()
            rows = result["results"]
            if not isinstance(rows, list) or len(rows) > 1:
                raise Uncertain()
            return rows
        except (ValueError, TypeError, KeyError) as exc:
            raise Uncertain() from exc

    def _read(self, identifier, values):
        rows = self._post(
            "read",
            {
                "idProperty": self.identity,
                "inputs": [{"id": identifier}],
                "properties": [self.identity, *values],
            },
        )
        if not rows:
            return {}
        props = rows[0]["properties"]
        if props.get(self.identity) != identifier:
            raise Uncertain()
        return props

    def observed(self, job):
        identifier, values = self._data(job)
        actual = self._read(identifier, values)
        return all(actual.get(k) == v for k, v in values.items())

    def send(self, job, key):
        identifier, values = self._data(job)
        try:
            actual = self._read(identifier, values)
        except Uncertain as exc:
            raise Retryable() from exc
        current = actual.get(self.revision)
        if current is not None:
            if not isinstance(current, str) or not current.isdecimal():
                raise Rejected()
            if int(current) > int(values[self.revision]):
                raise Rejected()
            if current == values[self.revision]:
                if all(actual.get(k) == v for k, v in values.items()):
                    return
                raise Rejected()
        rows = self._post(
            "upsert",
            {
                "inputs": [
                    {
                        "id": identifier,
                        "idProperty": self.identity,
                        "properties": values,
                    }
                ]
            },
        )
        if not rows or not rows[0].get("id"):
            raise Uncertain()


class REST:
    """One trusted endpoint and operation per account. Never interpolate job data."""

    capabilities = Capabilities(retry_owner="mailroom")

    def __init__(self, *, url, operation, method="POST", token=None, timeout=5):
        parts = urlsplit(url)
        if (
            method not in ("POST", "PUT", "PATCH")
            or not operation
            or parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.fragment
            or not 0 < timeout <= 10
            or (token is not None and (not token or not token.isprintable()))
        ):
            raise Rejected()
        self.url, self.operation, self.method = url, operation, method
        self.token, self.timeout = token, timeout

    def send(self, job, key):
        if job.operation != self.operation:
            raise Rejected()
        headers = {"Content-Type": "application/json", "Idempotency-Key": key}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        body = json.dumps(job.payload, allow_nan=False, separators=(",", ":")).encode()
        request(self.url, self.method, headers, body, self.timeout)

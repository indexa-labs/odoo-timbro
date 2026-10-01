# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime

FISCAL_EVENTS = frozenset(
    {
        "fiscal_document.artifacts_updated",
        "fiscal_document.ready",
        "fiscal_operation.processing",
        "fiscal_operation.authority_accepted_with_findings",
        "fiscal_operation.intervention_required",
        "fiscal_operation.authority_accepted",
        "fiscal_operation.authority_rejected",
        "fiscal_operation.rejected",
        "fiscal_operation.submission_outcome_unknown",
    }
)
MAX_WEBHOOK_BYTES = 1024 * 1024


class InvalidWebhook(ValueError):
    pass


def decode_signing_secret(secret: str):
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
        if len(key) != 32:
            raise ValueError
        return key
    except (AttributeError, TypeError, ValueError) as error:
        raise InvalidWebhook("Invalid signing secret") from error


def verify_signature(body: bytes, headers, secret: str, *, now=None):
    try:
        message_id = headers["webhook-id"]
        timestamp = headers["webhook-timestamp"]
        signatures = headers["webhook-signature"]
        if not message_id or not timestamp.isascii() or not timestamp.isdecimal():
            raise ValueError
        if abs((time.time() if now is None else now) - int(timestamp)) > 300:
            raise ValueError
        key = decode_signing_secret(secret)
        signed = message_id.encode("utf-8") + b"." + timestamp.encode("ascii") + b"." + body
        expected = base64.b64encode(hmac.digest(key, signed, "sha256")).decode("ascii")
        if not any(
            hmac.compare_digest(signature[3:], expected)
            for signature in signatures.split()
            if signature.startswith("v1,") and signature.isascii()
        ):
            raise ValueError
    except (KeyError, AttributeError, TypeError, ValueError) as error:
        raise InvalidWebhook("Invalid webhook signature") from error


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidWebhook("Duplicate event field")
        result[key] = value
    return result


def parse_event(body: bytes, message_id: str, organization_id: str, environment: str):
    try:
        event = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(event, dict) or event.get("object") != "event":
            raise ValueError
        event_id = str(uuid.UUID(event["id"]))
        if event_id != message_id or event["organization_id"] != organization_id:
            raise ValueError
        if event["environment"] != environment:
            raise ValueError
        sequence = event["sequence"]
        if not isinstance(sequence, str) or not sequence.isascii() or not sequence.isdecimal():
            raise ValueError
        if int(sequence) < 1:
            raise ValueError
        occurred_at = datetime.fromisoformat(event["occurred_at"].replace("Z", "+00:00"))
        if occurred_at.tzinfo is None or not isinstance(event["type"], str):
            raise ValueError
        operation_id = None
        if event["type"] in FISCAL_EVENTS:
            operation_id = str(uuid.UUID(event["data"]["fiscal_operation_id"]))
        return {"id": event_id, "type": event["type"], "sequence": sequence, "operation_id": operation_id}
    except (KeyError, AttributeError, TypeError, ValueError) as error:
        raise InvalidWebhook("Invalid webhook scope or envelope") from error


def body_digest(body: bytes):
    return hashlib.sha256(body).hexdigest()

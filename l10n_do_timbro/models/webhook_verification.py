from __future__ import annotations

import hashlib

from timbro_invoices import (
    parse_invoice_webhook_event,
    verify_webhook_signature,
)

MAX_WEBHOOK_BYTES = 1024 * 1024


def verify_signature(body: bytes, headers, secret: str, *, now=None):
    return verify_webhook_signature(body, headers, secret, now=now)


def parse_event(body: bytes, message_id: str, organization_id: str, environment: str, source_connection_id: str):
    event = parse_invoice_webhook_event(
        body,
        message_id=message_id,
        organization_id=organization_id,
        environment=environment,
        source_connection_id=source_connection_id,
    )
    return {
        "id": event["id"],
        "type": event["type"],
        "sequence": event["sequence"],
        "operation_id": event["data"]["id"],
    }


def body_digest(body: bytes):
    return hashlib.sha256(body).hexdigest()

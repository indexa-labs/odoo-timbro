from __future__ import annotations

import hashlib

from timbro_invoices import webhooks

MAX_WEBHOOK_BYTES = 1024 * 1024
OPERATION_EVENT_TYPES = frozenset({"invoice.accepted", "invoice.operatorRequired", "invoice.ready", "invoice.rejected"})


def verify_event(
    body: bytes,
    headers,
    *,
    secret: str,
    organization_id: str,
    environment: str,
    source_connection_id: str,
    now: float | None = None,
) -> dict:
    """Verify a delivery for one binding and return what its receipt records.

    Raises `WebhookVerificationError` when the signature, envelope, or scope does not match.
    """
    event = webhooks.verify(body=body, headers=headers, secret=secret, now=now)
    webhooks.verify_invoice_scope(
        event,
        organization_id=organization_id,
        environment=environment,
        source_connection_id=source_connection_id,
    )
    # A type this SDK does not know is still signed and scoped; Odoo keeps it as unsupported.
    handled = webhooks.is_known_event(event) and event["type"] in OPERATION_EVENT_TYPES
    return {
        "id": event["id"],
        "type": event["type"],
        "sequence": event["sequence"] if handled else str(event.get("sequence") or "0"),
        "operation_id": event["data"]["id"] if handled else None,
    }


def body_digest(body: bytes):
    return hashlib.sha256(body).hexdigest()

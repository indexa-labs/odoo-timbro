# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import re
from datetime import datetime

try:
    from .client import TimbroHttpError
except ImportError:  # direct import for dependency-free contract tests
    from client import TimbroHttpError


DOCUMENT_TYPES = ("31", "32", "33", "34", "41", "43", "44", "45", "46", "47")
UNAVAILABLE_REASONS = {
    "authorization_missing",
    "authorization_not_active",
    "authorization_not_verified",
    "authorization_not_observed",
    "range_exhausted",
    "authorization_expiration_invalid",
    "authorization_expired",
    "authorization_range_overlap",
}
AUTHORIZATION_STATES = {"active", "suspended", "cancelled", "superseded", "exhausted", "conflicting"}
SEQUENCE_PATTERN = re.compile(r"^[0-9]{1,10}$")


def _invalid(message: str) -> TimbroHttpError:
    return TimbroHttpError(
        "invalid_readiness_response",
        message,
        retryable=True,
        action="Refresh readiness and inspect Timbro if the response remains invalid",
    )


def _sequence(value, field: str) -> str:
    if not isinstance(value, str) or not SEQUENCE_PATTERN.fullmatch(value):
        raise _invalid(f"Timbro returned an invalid {field} sequence")
    return value


def _expiry(value) -> str | None:
    if value is None:
        return None
    try:
        return datetime.strptime(value, "%d-%m-%Y").date().isoformat()
    except (TypeError, ValueError) as exc:
        raise _invalid("Timbro returned an invalid fiscal range expiry") from exc


def normalize_readiness(
    numbering: dict,
    custody: dict,
    *,
    source_connection_id: str,
    environment: str,
) -> dict:
    """Validate remote authority facts before projecting them into Odoo."""
    if not isinstance(numbering, dict) or numbering.get("object") != "fiscal_number_authorization_readiness":
        raise _invalid("Timbro returned an unknown fiscal-number readiness resource")
    if numbering.get("source_connection_id") != source_connection_id:
        raise _invalid("Timbro returned readiness for another Source connection")
    if numbering.get("environment") != environment:
        raise _invalid("Timbro returned fiscal-number readiness for another environment")

    legal_issuer_id = numbering.get("legal_issuer_id")
    if not isinstance(legal_issuer_id, str) or not legal_issuer_id:
        raise _invalid("Timbro returned fiscal-number readiness without a legal issuer")
    try:
        effective_on = datetime.strptime(numbering.get("effective_on"), "%Y-%m-%d").date().isoformat()
    except (TypeError, ValueError) as exc:
        raise _invalid("Timbro returned an invalid readiness effective date") from exc

    if not isinstance(custody, dict) or custody.get("environment") != environment:
        raise _invalid("Timbro returned certificate readiness for another environment")
    if custody.get("legal_issuer_id") != legal_issuer_id:
        raise _invalid("Timbro returned certificate and numbering readiness for different legal issuers")
    custody_status = custody.get("status")
    if custody_status not in {
        "not_configured",
        "awaiting_certificate_registration",
        "unobserved",
        "ready",
        "unavailable",
    }:
        raise _invalid("Timbro returned an unknown certificate readiness status")

    documents = numbering.get("documents")
    expected_keys = {f"e{document_type}" for document_type in DOCUMENT_TYPES}
    if not isinstance(documents, dict) or set(documents) != expected_keys:
        raise _invalid("Timbro did not return readiness for all ten e-CF document types")

    rows = []
    for document_type in DOCUMENT_TYPES:
        document = documents[f"e{document_type}"]
        if not isinstance(document, dict) or document.get("document_type") != document_type:
            raise _invalid(f"Timbro returned mismatched E{document_type} readiness")
        status = document.get("status")
        selected = document.get("selected")
        reason = document.get("unavailable_reason")
        if status == "action_required":
            if selected is not None or reason not in UNAVAILABLE_REASONS:
                raise _invalid(f"Timbro returned incomplete E{document_type} action details")
            rows.append({
                "document_type": document_type,
                "status": status,
                "unavailable_reason": reason,
                "effective_on": effective_on,
            })
            continue
        if status != "ready" or not isinstance(selected, dict) or reason is not None:
            raise _invalid(f"Timbro returned incomplete E{document_type} range details")
        authorization_state = selected.get("state")
        authorization_id = selected.get("authorization_id")
        remaining_capacity = selected.get("remaining_capacity")
        if authorization_state != "active" or not isinstance(authorization_id, str) or not authorization_id:
            raise _invalid(f"Timbro returned an invalid E{document_type} authorization")
        if isinstance(remaining_capacity, bool) or not isinstance(remaining_capacity, int) or remaining_capacity < 0:
            raise _invalid(f"Timbro returned an invalid E{document_type} remaining capacity")
        verified_next_unused = selected.get("verified_next_unused")
        if not isinstance(verified_next_unused, dict) or verified_next_unused.get("kind") != "sequence":
            raise _invalid(f"Timbro returned an invalid E{document_type} verified next-unused sequence")
        starts_at = _sequence(selected.get("starts_at"), "range start")
        ends_at = _sequence(selected.get("ends_at"), "range end")
        verified_floor = _sequence(verified_next_unused.get("sequence"), "verified next-unused")
        next_available = _sequence(selected.get("next_available_sequence"), "next available")
        if not int(starts_at) <= int(verified_floor) <= int(next_available) <= int(ends_at):
            raise _invalid(f"Timbro returned inconsistent E{document_type} sequence bounds")
        rows.append({
            "document_type": document_type,
            "status": status,
            "unavailable_reason": None,
            "authorization_id": authorization_id,
            "authorization_state": authorization_state,
            "starts_at": starts_at,
            "ends_at": ends_at,
            "next_available_sequence": next_available,
            "remaining_capacity": str(remaining_capacity),
            "expires_on": _expiry(selected.get("expires_on")),
            "effective_on": effective_on,
        })

    return {
        "legal_issuer_id": legal_issuer_id,
        "custody_status": custody_status,
        "effective_on": effective_on,
        "rows": rows,
    }

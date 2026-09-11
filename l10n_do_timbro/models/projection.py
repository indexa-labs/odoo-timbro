# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

def normalize_projection(projection: dict) -> dict:
    """Normalize the tagged operation projection without guessing authority state."""
    outcome = projection.get("outcome") or {}
    outcome_name = outcome.get("outcome") if isinstance(outcome, dict) else outcome
    status = {
        "pending": "processing", "processing": "processing", "accepted": "accepted",
        "accepted_with_findings": "accepted_with_findings", "rejected": "rejected",
        "authority_rejected": "authority_rejected",
        "operator_required": "intervention_required",
        "outcome_unknown": "outcome_unknown",
        "intervention_required": "intervention_required",
        "failed": "blocked",
    }.get(outcome_name or "processing", "processing")
    identity = outcome.get("fiscal_identity") if isinstance(outcome, dict) else None
    signed = projection.get("signed_document") or {}
    printed = projection.get("printed_representation") or {}
    return {
        "status": status,
        "outcome_name": outcome_name or "processing",
        "fiscal_number": identity.get("fiscal_number") if isinstance(identity, dict) else None,
        "accepted_at": projection.get("accepted_at"),
        "signed_status": signed.get("status", "pending"),
        "signed_sha256": signed.get("sha256"),
        "printed_status": printed.get("status", "pending"),
        "printed_result_code": printed.get("result_code"),
        "printed_sha256": printed.get("pdf_sha256"),
        "printed_profile": (printed.get("profile_identity") or {}).get("profile") if isinstance(printed.get("profile_identity"), dict) else printed.get("profile_identity"),
        "printed_profile_version": (printed.get("profile_identity") or {}).get("profile_version") if isinstance(printed.get("profile_identity"), dict) else None,
        "printed_byte_length": printed.get("byte_length"),
        "printed_page_count": printed.get("page_count"),
    }

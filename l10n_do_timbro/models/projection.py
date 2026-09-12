# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

try:
    from .client import TimbroHttpError
except ImportError:  # direct import for dependency-free contract tests
    from client import TimbroHttpError


CURRENT_OUTCOMES = frozenset({
    "rejected",
    "processing",
    "outcome_unknown",
    "accepted",
    "accepted_with_findings",
    "authority_rejected",
    "intervention_required",
})

PRINTED_PROFILE_VERSIONS = {
    "receipt_80mm": "receipt_80mm.v1",
    "a4": "a4.v1",
}


def _invalid(message: str) -> TimbroHttpError:
    return TimbroHttpError(
        "invalid_operation_projection",
        message,
        retryable=True,
        action="Retry the operation and inspect the Timbro response if it remains invalid.",
    )


def _validate_profile_identity(printed: dict) -> None:
    profile_identity = printed.get("profile_identity")
    if profile_identity is None:
        if printed.get("status") == "ready":
            raise _invalid("Timbro returned a ready printed representation without profile identity")
        return
    if not isinstance(profile_identity, dict):
        raise _invalid("Timbro returned a scalar printed representation profile identity")

    profile = profile_identity.get("profile")
    profile_version = profile_identity.get("profile_version")
    if not isinstance(profile, str) or not isinstance(profile_version, str):
        raise _invalid("Timbro returned an incomplete printed representation profile identity")
    if PRINTED_PROFILE_VERSIONS.get(profile) != profile_version:
        raise _invalid("Timbro returned an unknown printed representation profile identity")


def normalize_projection(projection: dict) -> dict:
    """Normalize the tagged operation projection without guessing authority state."""
    if not isinstance(projection, dict):
        raise _invalid("Timbro returned a non-object operation projection")
    if "outcome" not in projection:
        raise _invalid("Timbro returned an operation projection without an outcome")

    outcome = projection["outcome"]
    if not isinstance(outcome, dict):
        raise _invalid("Timbro returned a scalar operation outcome")
    outcome_name = outcome.get("outcome")
    if not isinstance(outcome_name, str) or outcome_name not in CURRENT_OUTCOMES:
        raise _invalid("Timbro returned an unknown operation outcome")

    status = {
        "processing": "processing", "accepted": "accepted",
        "accepted_with_findings": "accepted_with_findings", "rejected": "rejected",
        "authority_rejected": "authority_rejected",
        "outcome_unknown": "outcome_unknown",
        "intervention_required": "intervention_required",
    }[outcome_name]
    identity = outcome.get("fiscal_identity") if isinstance(outcome, dict) else None
    signed = projection.get("signed_document") or {}
    printed = projection.get("printed_representation") or {}
    if not isinstance(signed, dict):
        raise _invalid("Timbro returned a non-object signed document readiness resource")
    if not isinstance(printed, dict):
        raise _invalid("Timbro returned a non-object printed representation resource")
    _validate_profile_identity(printed)
    return {
        "status": status,
        "outcome_name": outcome_name,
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

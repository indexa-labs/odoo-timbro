# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

try:
    from .client import TimbroHttpError
except ImportError:  # direct import for dependency-free contract tests
    from client import TimbroHttpError


CURRENT_OUTCOMES = frozenset(
    {
        "rejected",
        "processing",
        "outcome_unknown",
        "accepted",
        "accepted_with_findings",
        "authority_rejected",
        "intervention_required",
    }
)

PRINTED_PROFILE_VERSIONS = {
    "receipt_80mm": "receipt_80mm.v1",
    "a4": "a4.v1",
}


def _invalid(message: str) -> TimbroHttpError:
    return TimbroHttpError(
        "invalid_operation_projection",
        message,
        retryable=False,
        action="Escríbenos para revisarla; Odoo no volverá a enviar esta factura.",
    )


def _validate_profile_identity(printed: dict) -> None:
    status = printed["status"]
    if "profile_identity" not in printed:
        if status == "ready":
            raise _invalid("Timbro envió un PDF listo sin su formato (profile identity)")
        return
    if status != "ready":
        raise _invalid("Timbro envió el formato de un PDF que no está listo (profile identity)")
    profile_identity = printed["profile_identity"]
    if not isinstance(profile_identity, dict):
        raise _invalid("Timbro envió un formato de PDF que Odoo no reconoce (profile identity)")
    if set(profile_identity) != {"profile", "profile_version"}:
        raise _invalid("Timbro envió un formato de PDF que Odoo no reconoce (profile identity)")

    profile = profile_identity.get("profile")
    profile_version = profile_identity.get("profile_version")
    if not isinstance(profile, str) or not isinstance(profile_version, str):
        raise _invalid("Timbro envió un formato de PDF incompleto (profile identity)")
    if PRINTED_PROFILE_VERSIONS.get(profile) != profile_version:
        raise _invalid("Timbro envió un formato de PDF desconocido (profile identity)")


def normalize_projection(projection: dict) -> dict:
    """Normalize the tagged operation projection without guessing authority state."""
    if not isinstance(projection, dict):
        raise _invalid("Timbro envió un estado de factura que Odoo no reconoce")
    if "outcome" not in projection:
        raise _invalid("Timbro envió el estado de la factura sin su resultado (outcome)")

    outcome = projection["outcome"]
    if not isinstance(outcome, dict):
        raise _invalid("Timbro envió un resultado de factura que Odoo no reconoce (outcome)")
    outcome_name = outcome.get("outcome")
    if not isinstance(outcome_name, str) or outcome_name not in CURRENT_OUTCOMES:
        raise _invalid("Timbro envió un resultado de factura desconocido (outcome)")

    status = {
        "processing": "processing",
        "accepted": "accepted",
        "accepted_with_findings": "accepted_with_findings",
        "rejected": "rejected",
        "authority_rejected": "authority_rejected",
        "outcome_unknown": "outcome_unknown",
        "intervention_required": "intervention_required",
    }[outcome_name]
    identity = outcome.get("fiscal_identity")
    for resource_name in ("signed_document", "printed_representation"):
        if resource_name not in projection:
            raise _invalid(f"Timbro envió el estado de la factura sin {resource_name}")
        if not isinstance(projection[resource_name], dict):
            raise _invalid(f"Timbro envió {resource_name} en un formato que Odoo no reconoce")
    signed = projection["signed_document"]
    printed = projection["printed_representation"]
    signed_status = signed.get("status")
    if not isinstance(signed_status, str) or signed_status not in {
        "not_applicable",
        "pending",
        "ready",
    }:
        raise _invalid("Timbro envió un estado desconocido para el XML firmado")
    printed_status = printed.get("status")
    if not isinstance(printed_status, str) or printed_status not in {
        "not_applicable",
        "pending",
        "ready",
        "unavailable",
    }:
        raise _invalid("Timbro envió un estado desconocido para el PDF")
    _validate_profile_identity(printed)
    profile_identity = printed.get("profile_identity")
    return {
        "status": status,
        "outcome_name": outcome_name,
        "fiscal_number": identity.get("fiscal_number") if isinstance(identity, dict) else None,
        "accepted_at": projection.get("accepted_at"),
        "signed_status": signed_status,
        "signed_sha256": signed.get("sha256"),
        "printed_status": printed_status,
        "printed_result_code": printed.get("result_code"),
        "printed_sha256": printed.get("pdf_sha256"),
        "printed_profile": profile_identity.get("profile") if isinstance(profile_identity, dict) else profile_identity,
        "printed_profile_version": (
            profile_identity.get("profile_version") if isinstance(profile_identity, dict) else None
        ),
        "printed_byte_length": printed.get("byte_length"),
        "printed_page_count": printed.get("page_count"),
    }

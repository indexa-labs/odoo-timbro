# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

try:
    from .client import TimbroHttpError
except ImportError:  # direct import for dependency-free contract tests
    from client import TimbroHttpError


INVOICE_STATUSES = {
    "rejected": "rejected",
    "processing": "processing",
    "verifying": "outcome_unknown",
    "accepted": "accepted",
    "acceptedWithObservations": "accepted_with_findings",
    "authorityRejected": "authority_rejected",
    "operatorRequired": "intervention_required",
}


def _invalid(message: str, *, code: str = "invalid_invoice_projection") -> TimbroHttpError:
    return TimbroHttpError(
        code,
        message,
        retryable=False,
        action="Escríbenos para revisarla; Odoo no volverá a enviar esta factura.",
    )


def _resource_status(resource: dict, name: str, allowed: set[str]) -> str:
    if not isinstance(resource, dict):
        raise _invalid(f"Timbro envió {name} en un formato que Odoo no reconoce")
    status = resource.get("status")
    if not isinstance(status, str) or status not in allowed:
        raise _invalid(f"Timbro envió un estado desconocido para {name}")
    return status


def normalize_projection(projection: dict, expected_request: dict | None = None) -> dict:
    """Project one canonical Invoice resource into Odoo's retained fiscal state."""
    if not isinstance(projection, dict):
        raise _invalid("Timbro envió un recurso de factura que Odoo no reconoce")
    status_name = _resource_status(projection, "la factura", set(INVOICE_STATUSES))
    source = projection.get("source")
    if not isinstance(source, dict):
        raise _invalid("Timbro envió la factura sin su referencia de origen")
    for key in ("id", "version", "contentSha256"):
        if not isinstance(source.get(key), str) or not source[key]:
            raise _invalid("Timbro envió una referencia de origen incompleta")

    if expected_request is not None:
        expected_source = expected_request.get("source") or {}
        expected = {
            "invoiceReference": expected_request.get("invoiceReference"),
            "type": expected_request.get("type"),
            "source.id": expected_source.get("id"),
            "source.version": expected_source.get("version"),
        }
        returned = {
            "invoiceReference": projection.get("invoiceReference"),
            "type": projection.get("type"),
            "source.id": source.get("id"),
            "source.version": source.get("version"),
        }
        for field, value in expected.items():
            if value is None or returned[field] != value:
                raise _invalid(f"Timbro devolvió una factura distinta al origen retenido ({field})")

    fiscal_identity = projection.get("fiscalIdentity")
    if status_name != "rejected":
        if not isinstance(fiscal_identity, dict):
            raise _invalid("Timbro envió el estado de factura sin identidad fiscal")
        if fiscal_identity.get("type") != projection.get("type"):
            raise _invalid("Timbro envió una identidad fiscal de otro tipo de factura")
    fiscal_number = fiscal_identity.get("eNcf") if isinstance(fiscal_identity, dict) else None

    files = projection.get("files")
    if not isinstance(files, dict):
        raise _invalid("Timbro envió la factura sin el estado de sus archivos")
    xml = files.get("xml")
    pdf = files.get("pdf")
    signed_status = _resource_status(xml, "el XML firmado", {"notApplicable", "pending", "ready"})
    printed_status = _resource_status(pdf, "el PDF", {"notApplicable", "pending", "ready", "unavailable"})
    accepted_at = projection.get("acceptedAt")
    mapped_status = INVOICE_STATUSES[status_name]
    if mapped_status in {"accepted", "accepted_with_findings"} and not (
        projection.get("id") and fiscal_number and accepted_at
    ):
        raise _invalid(
            "Timbro aceptó la factura sin identificador, e-NCF o fecha de aceptación",
            code="fiscal_identity_missing",
        )

    diagnostics = projection.get("diagnostics") or []
    if not isinstance(diagnostics, list) or any(not isinstance(item, dict) for item in diagnostics):
        raise _invalid("Timbro envió observaciones de factura en un formato que Odoo no reconoce")
    first = diagnostics[0] if diagnostics else {}
    return {
        "status": mapped_status,
        "outcome_name": status_name,
        "fiscal_number": fiscal_number,
        "accepted_at": accepted_at,
        "signed_status": {"notApplicable": "not_applicable"}.get(signed_status, signed_status),
        "signed_sha256": xml.get("sha256"),
        "printed_status": {"notApplicable": "not_applicable"}.get(printed_status, printed_status),
        "printed_result_code": pdf.get("resultCode"),
        "printed_sha256": pdf.get("pdfSha256"),
        "printed_profile": None,
        "printed_profile_version": None,
        "printed_byte_length": pdf.get("byteLength"),
        "printed_page_count": pdf.get("pageCount"),
        "diagnostic_code": first.get("code"),
        "diagnostic_message": first.get("message"),
    }

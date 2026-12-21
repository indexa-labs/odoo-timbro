# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

# `_lt` only marks text for extraction; the Odoo layer translates it with `env._` (see `mapping_error_text`).
# pylint: disable=prefer-env-translation

from datetime import UTC, datetime

from odoo.addons.timbro.models.client import TimbroRefusal

from ..mapping.errors import _lt

INVOICE_STATUSES = {
    "rejected": "rejected",
    "processing": "processing",
    "verifying": "outcome_unknown",
    "accepted": "accepted",
    "acceptedWithObservations": "accepted_with_findings",
    "authorityRejected": "authority_rejected",
    "operatorRequired": "intervention_required",
    "closed": "closed",
}
ACCEPTED_INVOICE_STATUSES = frozenset({"accepted", "accepted_with_findings"})


def _invalid(message: str, *, code: str = "invalid_invoice_projection", **params) -> TimbroRefusal:
    return TimbroRefusal(
        code,
        message,
        retryable=False,
        action=_lt("Contact us to review it. Odoo will not send this invoice again."),
        params=params,
    )


def _resource_status(resource: dict, name: str, allowed: set[str]) -> str:
    if not isinstance(resource, dict):
        raise _invalid(_lt("Timbro sent %(name)s in a format that Odoo does not recognize"), name=name)
    status = resource.get("status")
    if not isinstance(status, str) or status not in allowed:
        raise _invalid(_lt("Timbro sent an unknown status for %(name)s"), name=name)
    return status


def _timestamp(value, name: str) -> datetime | None:
    """Read an RFC 3339 timestamp as the naive UTC datetime that Odoo stores, to the second."""
    if value in (None, ""):
        return None
    try:
        moment = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        moment = None
    if moment is None or moment.tzinfo is None:
        raise _invalid(_lt("Timbro sent %(name)s in a format that Odoo does not recognize"), name=name)
    return moment.astimezone(UTC).replace(tzinfo=None, microsecond=0)


COLLECTION_STATUSES = frozenset({"free", "collecting", "partial", "paid"})


def _collection_summary(projection: dict) -> dict | None:
    collection = projection.get("collection")
    if collection is None:
        return None
    if not isinstance(collection, dict) or collection.get("status") not in COLLECTION_STATUSES:
        raise _invalid(_lt("Timbro sent the invoice collection summary in a format that Odoo does not recognize"))
    for key in ("invoiced", "collected", "reserved", "available"):
        amount = collection.get(key)
        if (
            not isinstance(amount, dict)
            or not isinstance(amount.get("currency"), str)
            or not isinstance(amount.get("value"), str)
        ):
            raise _invalid(_lt("Timbro sent the invoice collection summary in a format that Odoo does not recognize"))
    return collection


def normalize_projection(projection: dict, expected_request: dict | None = None) -> dict:
    """Project one canonical Invoice resource into Odoo's retained fiscal state."""
    if not isinstance(projection, dict):
        raise _invalid(_lt("Timbro sent an invoice resource that Odoo does not recognize"))
    status_name = _resource_status(projection, _lt("the invoice"), set(INVOICE_STATUSES))
    source = projection.get("source")
    if not isinstance(source, dict):
        raise _invalid(_lt("Timbro sent the invoice without its source reference"))
    for key in ("id", "version", "contentSha256"):
        if not isinstance(source.get(key), str) or not source[key]:
            raise _invalid(_lt("Timbro sent an incomplete source reference"))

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
                raise _invalid(
                    _lt("Timbro returned an invoice that does not match the one Odoo sent (%(field)s)"), field=field
                )

    fiscal_identity = projection.get("fiscalIdentity")
    if status_name != "rejected":
        if not isinstance(fiscal_identity, dict):
            raise _invalid(_lt("Timbro sent the invoice status without a fiscal identity"))
        if fiscal_identity.get("type") != projection.get("type"):
            raise _invalid(_lt("Timbro sent a fiscal identity of another document type"))
    fiscal_number = fiscal_identity.get("eNcf") if isinstance(fiscal_identity, dict) else None
    signature = fiscal_identity.get("signature") if isinstance(fiscal_identity, dict) else None
    if signature is not None and not (
        isinstance(signature, dict)
        and all(isinstance(signature.get(key), str) and signature[key] for key in ("securityCode", "signedAt"))
        and str(signature.get("verificationUrl") or "").startswith("https://")
    ):
        raise _invalid(_lt("Timbro sent the e-CF signature in a format that Odoo does not recognize"))

    files = projection.get("files")
    if not isinstance(files, dict):
        raise _invalid(_lt("Timbro sent the invoice without the status of its files"))
    xml = files.get("xml")
    pdf = files.get("pdf")
    signed_status = _resource_status(xml, _lt("the signed XML"), {"notApplicable", "pending", "ready"})
    printed_status = _resource_status(pdf, _lt("the PDF"), {"notApplicable", "pending", "ready", "unavailable"})
    accepted_at = _timestamp(projection.get("acceptedAt"), _lt("the acceptance date"))
    signed_at = _timestamp(signature["signedAt"], _lt("the signature date")) if signature else None
    mapped_status = INVOICE_STATUSES[status_name]
    if mapped_status in ACCEPTED_INVOICE_STATUSES and not (projection.get("id") and fiscal_number and accepted_at):
        raise _invalid(
            _lt("Timbro accepted the invoice without an identifier, e-NCF, or acceptance date"),
            code="fiscal_identity_missing",
        )

    diagnostics = projection.get("diagnostics") or []
    if not isinstance(diagnostics, list) or any(not isinstance(item, dict) for item in diagnostics):
        raise _invalid(_lt("Timbro sent invoice diagnostics in a format that Odoo does not recognize"))
    first = diagnostics[0] if diagnostics else {}
    return {
        "status": mapped_status,
        "outcome_name": status_name,
        "fiscal_number": fiscal_number,
        "signature": signature,
        "accepted_at": accepted_at,
        "signed_at": signed_at,
        "signed_status": {"notApplicable": "not_applicable"}.get(signed_status, signed_status),
        "signed_sha256": xml.get("sha256"),
        "printed_status": {"notApplicable": "not_applicable"}.get(printed_status, printed_status),
        "printed_sha256": pdf.get("pdfSha256"),
        "diagnostic_code": first.get("code"),
        "diagnostic_message": first.get("message"),
        "collection": _collection_summary(projection),
    }

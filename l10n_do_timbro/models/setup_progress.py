# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""What stands between a business and issuing e-CF, read from Timbro's business resource.

The result is language-neutral so that each viewer reads the checklist in their own language.
"""

MODES = ("test", "live")
# A requirement that stops no capability but still tells the merchant to act.
ADVISORY_CODES = frozenset({"signing_certificate_expiring"})
# Merchant-facing requirement codes that mean the same thing as an e-CF type's readiness reason.
ISSUER_CODES = frozenset(
    {
        "commercial_name_required",
        "address_required",
        "location_required",
        "phone_required",
        "default_income_type_required",
        "contact_email_verification_required",
        "fiscal_details_rejected",
        "legal_issuer_profile_required",
        "legal_issuer_sync_pending",
        "taxpayer_registration_required",
    }
)
# What a type's readiness reason asks of the merchant, with the requirement that names it and the modes it applies to.
REASON_CLASSES = {
    "legal_issuer_profile_incomplete": ("legal_issuer_profile_required", "merchant", MODES),
    "signing_certificate_missing": ("signing_certificate_required", "merchant", MODES),
    "signing_certificate_expired": ("signing_certificate_required", "merchant", MODES),
    "signing_certificate_not_yet_valid": ("signing_certificate_required", "merchant", MODES),
    "authorization_missing": ("sequence_required", "merchant", ("live",)),
    "range_exhausted": ("sequence_required", "merchant", ("live",)),
    "authorization_expired": ("sequence_required", "merchant", ("live",)),
    "authorization_expiration_invalid": ("sequence_required", "merchant", ("live",)),
    "authorization_range_overlap": ("sequence_required", "merchant", ("live",)),
    "sequence_rejected_by_dgii": ("sequence_required", "merchant", ("live",)),
    "authorization_not_active": ("sequence_confirmation_pending", "dgii", ("live",)),
    "authorization_not_observed": ("sequence_confirmation_pending", "dgii", ("live",)),
}
# Requirements whose messages come from the DGII and are worth showing as they are.
VERBATIM_MESSAGE_CODES = frozenset({"test_fiscal_document_rejected"})


def _covers(code, synthetic_code):
    return code in ISSUER_CODES if synthetic_code == "legal_issuer_profile_required" else code == synthetic_code


def _item(code, owner, document_types=(), reasons=(), messages=()):
    return {
        "code": code,
        "owner": owner,
        "document_types": list(document_types),
        "reasons": list(reasons),
        "messages": list(messages),
    }


def setup_progress(business: dict, key_mode: str) -> dict:
    """Return each mode's invoicing status and the items still missing, for the given business resource.

    A requirement without a mode belongs to the API key's mode.
    """
    progress = {}
    invoicing = business.get("invoicing") or {}
    for mode in MODES:
        items = []
        for requirement in business.get("requirements") or []:
            if requirement.get("mode", key_mode) != mode:
                continue
            if "invoices" not in requirement["blocks"] and requirement["code"] not in ADVISORY_CODES:
                continue
            errors = requirement.get("errors") or []
            items.append(
                _item(
                    requirement["code"],
                    requirement["owner"],
                    requirement.get("documentTypes") or [],
                    [error["code"] for error in errors],
                    [error["message"] for error in errors[:3]] if requirement["code"] in VERBATIM_MESSAGE_CODES else [],
                )
            )
        # A type's own reason fills a gap only: a requirement that already names the cause keeps the server's words.
        named = {item["code"] for item in items}
        synthetic = {}
        for entry in (invoicing.get(mode) or {}).get("documentTypes") or []:
            if entry["status"] != "actionRequired":
                continue
            for reason in entry["reasons"]:
                code, owner, modes = REASON_CLASSES.get(reason, (None, None, ()))
                if mode not in modes or any(_covers(name, code) for name in named):
                    continue
                item = synthetic.setdefault(code, _item(code, owner))
                if entry["type"] not in item["document_types"]:
                    item["document_types"].append(entry["type"])
                if reason not in item["reasons"]:
                    item["reasons"].append(reason)
        if "signing_certificate_required" in synthetic:
            items = [item for item in items if item["code"] != "signing_certificate_expiring"]
        items.extend(synthetic.values())
        status = (((business.get("capabilities") or {}).get("invoices") or {}).get(mode) or {}).get("status")
        if status != "active" and not items:
            items.append(_item("setup_incomplete", "timbro"))
        progress[mode] = {"status": status, "items": items}
    return progress

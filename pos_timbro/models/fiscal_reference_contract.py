# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Pure validation for the Checkout external fiscal-reference contract."""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal


class FiscalReferenceContractError(ValueError):
    """A Payment response cannot be accepted as the requested fiscal reference."""

    def __init__(
        self,
        code,
        message,
        *,
        retryable=False,
        action="Inspect the Payment and fiscal operation before retrying.",
    ):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.action = action
        self.path = None
        self.request_id = None


def canonical_sale_sha256(sale: dict) -> str:
    encoded = json.dumps(sale, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _fail(code, message):
    raise FiscalReferenceContractError(code, message)


def _minor_units(value, currency, decimal_places):
    if not isinstance(value, dict) or value.get("currency") != currency:
        return None
    raw = value.get("value")
    if (
        not isinstance(raw, str)
        or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", raw)
        or len(raw.partition(".")[2]) > decimal_places
    ):
        return None
    return int(Decimal(raw) * (Decimal(10) ** decimal_places))


def validate_attached_payment(
    payment: dict,
    *,
    payment_id: str,
    source_id: str,
    source_version: str,
    sale: dict,
    currency: str,
    amount_minor_units: int,
    decimal_places: int = 2,
    fiscal_document_revision: int,
    operation_id: str,
    e_ncf: str,
    accepted_at: str,
) -> dict:
    """Validate the complete response before acknowledging callback delivery."""
    if not isinstance(payment, dict) or payment.get("object") != "payment":
        _fail("checkout_payment_response_invalid", "Checkout did not return a Payment resource.")
    if payment.get("id") != payment_id:
        _fail("checkout_payment_identity_conflict", "Checkout returned a different Payment identifier.")
    if payment.get("status") != "succeeded":
        _fail("checkout_payment_status_conflict", "The Payment is no longer succeeded after fiscal reference delivery.")
    source = payment.get("source")
    if not isinstance(source, dict) or source.get("id") != source_id or source.get("version") != source_version:
        _fail("checkout_payment_source_conflict", "The Payment belongs to a different immutable source revision.")
    returned_sale = payment.get("sale")
    if not isinstance(returned_sale, dict) or canonical_sale_sha256(returned_sale) != canonical_sale_sha256(sale):
        _fail("checkout_payment_sale_conflict", "The Payment sale differs from the retained POS sale snapshot.")
    amount = payment.get("amount")
    if _minor_units(amount, currency, decimal_places) != amount_minor_units:
        _fail("checkout_payment_amount_conflict", "The Payment amount differs from the retained POS amount.")
    fiscal_document = payment.get("fiscalDocument")
    if not isinstance(fiscal_document, dict) or fiscal_document.get("status") != "accepted":
        _fail("checkout_fiscal_reference_not_accepted", "Checkout did not return an accepted fiscal document.")
    if type(fiscal_document.get("revision")) is not int or fiscal_document.get("revision") != fiscal_document_revision:
        _fail(
            "checkout_fiscal_document_revision_conflict",
            "Checkout returned the accepted reference for a different fiscal-document revision.",
        )
    external = fiscal_document.get("externalReference")
    if not isinstance(external, dict):
        _fail("checkout_fiscal_reference_missing", "Checkout returned no external fiscal reference.")
    expected = {
        "provider": "timbro",
        "fiscalDocumentId": operation_id,
        "eNcf": e_ncf,
        "acceptedAt": accepted_at,
    }
    if external != expected:
        _fail("checkout_fiscal_reference_conflict", "Checkout returned a different accepted Timbro reference.")
    return payment


def build_fiscal_reference_request(*, revision, operation_id, e_ncf, accepted_at):
    return {
        "fiscalDocumentRevision": revision,
        "timbroFiscalDocumentId": operation_id,
        "eNcf": e_ncf,
        "acceptedAt": accepted_at,
    }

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


def validate_invoice_association(
    payment: dict,
    *,
    payment_id: str,
    invoice_id: str,
    source_id: str,
    source_version: str,
    sale: dict,
    currency: str,
    amount_minor_units: int,
    decimal_places: int = 2,
) -> dict:
    """Validate the canonical Payment association before acknowledging delivery."""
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
    if payment.get("invoiceId") != invoice_id:
        _fail("checkout_invoice_association_conflict", "Checkout returned a different Invoice association.")
    return payment


def build_invoice_association_request(invoice_id):
    return {"invoiceId": invoice_id}

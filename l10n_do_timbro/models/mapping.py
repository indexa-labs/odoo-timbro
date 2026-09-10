# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Pure source-to-Timbro mapping.

This module deliberately maps values already computed by Odoo. It does not
calculate Dominican tax or numbering rules.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation


class MappingError(ValueError):
    """An invoice cannot be represented by the reviewed source contract."""

    def __init__(self, code: str, message: str, action: str):
        super().__init__(message)
        self.code = code
        self.action = action


def _decimal(value, places: int, field: str) -> str:
    try:
        number = Decimal(str(value or "0"))
    except (InvalidOperation, ValueError) as exc:
        raise MappingError(
            "invalid_decimal", f"{field} is not a decimal value", f"Correct {field} before posting."
        ) from exc
    quantum = Decimal(1).scaleb(-places)
    if number < 0:
        raise MappingError("negative_decimal", f"{field} cannot be negative", f"Correct {field} and retry.")
    if number.as_tuple().exponent < -places:
        raise MappingError(
            "decimal_precision",
            f"{field} has more than {places} decimal places",
            f"Round {field} using the invoice currency precision and retry.",
        )
    return format(number.quantize(quantum), "f")


def _date(value, field: str) -> str:
    if not value:
        raise MappingError("missing_date", f"{field} is required", f"Set {field} and retry.")
    return value.strftime("%d-%m-%Y") if hasattr(value, "strftime") else str(value)


def build_issue_request(snapshot: dict, *, numbering_mode: str = "central") -> dict:
    """Build the exact JSON object accepted by ``fiscalDocuments.issue``.

    ``snapshot`` is an adapter-owned, immutable view of an Odoo move. Keeping
    this function free of ORM objects makes replay behavior deterministic and
    independently testable. Timbro owns source-content hashing.
    """
    if numbering_mode not in {"central", "external"}:
        raise MappingError("invalid_numbering_mode", "Unknown numbering mode", "Choose central numbering.")
    external_number = snapshot.get("external_fiscal_number")
    if numbering_mode == "external" and not external_number:
        raise MappingError(
            "external_number_missing",
            "External numbering requires an explicit fiscal number",
            "Enter the approved e-NCF in the advanced invoice field or use central numbering.",
        )
    if numbering_mode == "external" and not re.fullmatch(r"E32[0-9]{10}", str(external_number)):
        raise MappingError("external_number_invalid", "External E32 fiscal number has the wrong format", "Use E32 followed by exactly ten digits.")
    if snapshot.get("currency") != "DOP":
        raise MappingError(
            "unsupported_currency",
            "The first E32 slice accepts Dominican peso invoices only",
            "Use DOP or add an approved exchange-rate mapping before retrying.",
        )
    lines = []
    for line in snapshot.get("lines", []):
        treatment = line.get("tax_treatment")
        if treatment not in {"itbis_18", "itbis_16", "zero_rated", "exempt", "non_billable"}:
            raise MappingError(
                "tax_treatment_missing",
                f"No explicit Timbro tax treatment is configured for line {line.get('source_line_id')}",
                "Set the tax treatment on every invoice tax and retry.",
            )
        lines.append(
            {
                "source_line_id": str(line["source_line_id"]),
                "description": str(line["description"] or ""),
                "item_kind": line.get("item_kind", "good"),
                "measurement_unit": line.get("measurement_unit", "unit"),
                "quantity": _decimal(line.get("quantity"), 2, "quantity"),
                "unit_price": _decimal(line.get("gross_unit_price", line.get("unit_price")), 4, "tax-inclusive unit price"),
                "tax_treatment": treatment,
            }
        )
    if not lines:
        raise MappingError("empty_invoice", "An E32 invoice needs at least one line", "Add a line and retry.")
    payment_terms = {"terms": "cash"}
    if snapshot.get("payment_due"):
        payment_terms = {"terms": "credit", "due_on": _date(snapshot["payment_due"], "payment due date")}
    sale = {
        "currency": {"kind": "dop"},
        "declared_totals": {
            "net": _decimal(snapshot.get("amount_untaxed"), 2, "untaxed total"),
            "non_billable": "0.00",
            "tax": _decimal(snapshot.get("amount_tax"), 2, "tax total"),
            "total": _decimal(snapshot.get("amount_total"), 2, "total"),
        },
        "internal_invoice_number": snapshot.get("internal_invoice_number") or None,
        "internal_order_number": str(snapshot["internal_order_number"]),
        "lines": lines,
        "payment_terms": payment_terms,
    }
    return {
        "action": {"kind": "issue"},
        "document": {"kind": "consumer", "buyer": {"identity_kind": "anonymous"}, "sale": sale},
        "printed_representation_profile": "a4",
        "numbering_instruction": (
            {"kind": "central_assignment"}
            if numbering_mode == "central"
            else {"kind": "external_assignment", "fiscal_number": str(external_number)}
        ),
        "source_record_id": str(snapshot["source_record_id"]),
        "source_revision": int(snapshot.get("source_revision", 1)),
    }

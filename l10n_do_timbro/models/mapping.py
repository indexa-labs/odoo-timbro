# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Pure Odoo-to-Timbro Source mapping for the all-ten contract.

Odoo owns commercial calculation. This module projects those values into the
Source fiscal-operation wire vocabulary; Timbro owns fiscal canonicalization.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation


class MappingError(ValueError):
    """A move cannot be represented by the reviewed Source contract."""

    def __init__(self, code: str, message: str, action: str):
        super().__init__(message)
        self.code = code
        self.action = action


SUPPORTED_DOCUMENT_TYPES = {str(code) for code in (31, 32, 33, 34, 41, 43, 44, 45, 46, 47)}
TAX_TREATMENTS = {"itbis_18", "itbis_16", "zero_rated", "exempt", "non_billable"}
FOREIGN_CURRENCIES = {
    "BRL", "CAD", "CHF", "CHY", "XDR", "DKK", "EUR", "GBP", "JPY", "NOK",
    "SCP", "SEK", "USD", "VEF", "HTG", "MXN", "COP",
}
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
EXPIRY_REQUIRED_DOCUMENT_TYPES = {"31", "33", "41", "44", "45", "46", "47"}
EXPIRY_FORBIDDEN_DOCUMENT_TYPES = {"32", "34", "43"}
PAYMENT_METHODS = {
    "1": "1", "cash": "1",
    "2": "2", "bank_transfer": "2", "transfer": "2", "cheque": "2", "check": "2", "deposit": "2",
    "3": "3", "card": "3",
    "4": "4", "credit_sale": "4", "credit": "4",
    "5": "5", "gift_certificate": "5",
    "6": "6", "barter": "6",
    "7": "7", "credit_note": "7",
    "8": "8", "other": "8",
}
MEASUREMENT_UNITS = {
    "unit": "31", "piece": "31", "kilogram": "8", "litre": "9", "liter": "9", "metre": "10",
    "31": "31", "43": "43", "un": "31", "u": "31", "kg": "8", "l": "9", "m": "10",
}
GOVERNMENT_KINDS = {"central_government", "decentralized_or_autonomous", "social_security", "other_noncommercial_government"}
SPECIAL_REGIME_BASIS_KINDS = {"special_law", "ratified_contract", "ratified_agreement"}


def _decimal(value, places: int, field: str, *, absolute: bool = False) -> str:
    try:
        number = Decimal(str(value if value is not None else "0"))
    except (InvalidOperation, ValueError) as exc:
        raise MappingError("invalid_decimal", f"{field} is not a decimal value", f"Correct {field} before posting.") from exc
    if absolute:
        number = abs(number)
    if number < 0:
        raise MappingError("negative_decimal", f"{field} cannot be negative", f"Correct {field} and retry.")
    quantum = Decimal(1).scaleb(-places)
    if number.as_tuple().exponent < -places:
        raise MappingError("decimal_precision", f"{field} has more than {places} decimal places", f"Round {field} using the invoice currency precision and retry.")
    return format(number.quantize(quantum), "f")


def _positive_decimal(value, places: int, field: str) -> str:
    result = _decimal(value, places, field)
    if Decimal(result) <= 0:
        raise MappingError("non_positive_decimal", f"{field} must be greater than zero", f"Correct {field} and retry.")
    return result


def _text(value, field: str, maximum: int, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    result = str(value or "")
    if not result.strip() or len(result) > maximum:
        raise MappingError("text_invalid", f"{field} must be nonblank and at most {maximum} characters", f"Correct {field} and retry.")
    return result


def _date(value, field: str) -> str:
    if not value:
        raise MappingError("missing_date", f"{field} is required", f"Set {field} and retry.")
    result = value.strftime("%d-%m-%Y") if hasattr(value, "strftime") else str(value)
    try:
        datetime.strptime(result, "%d-%m-%Y")
    except (TypeError, ValueError) as exc:
        raise MappingError("invalid_date", f"{field} is not a valid Source date", f"Use day-month-year for {field} and retry.") from exc
    return result


def _document_type(snapshot: dict) -> str:
    document_type = str(snapshot.get("document_type") or "32")
    if document_type not in SUPPORTED_DOCUMENT_TYPES:
        raise MappingError("document_type_unknown", f"E{document_type} is not supported by this connector", "Choose one of E31, E32, E33, E34, E41, E43, E44, E45, E46, or E47.")
    return document_type


def _tax_id(value, field: str) -> str:
    normalized = re.sub(r"[- ]", "", str(value or ""))
    if not re.fullmatch(r"[0-9]{9}(?:[0-9]{2})?", normalized):
        raise MappingError("tax_id_invalid", f"{field} is not a Dominican taxpayer identifier", f"Correct {field} and retry.")
    return normalized


def _buyer(snapshot: dict, *, required: bool = False) -> dict:
    buyer = snapshot.get("buyer") or {}
    kind = buyer.get("identity_kind") or snapshot.get("buyer_identity_kind")
    if kind == "anonymous":
        if required:
            raise MappingError(
                "buyer_required",
                "This document requires an identified buyer",
                "Select a domestic or foreign buyer and retry.",
            )
        return {"identity_kind": "anonymous"}
    if kind is None and not required and not (buyer.get("tax_id") or snapshot.get("buyer_tax_id")):
        return {"identity_kind": "anonymous"}
    if kind == "foreign":
        return {
            "identity_kind": "foreign",
            "foreign_identifier": _text(buyer.get("foreign_identifier") or snapshot.get("buyer_foreign_identifier"), "buyer foreign identifier", 20),
            "legal_name": _text(buyer.get("legal_name") or snapshot.get("buyer_legal_name"), "buyer legal name", 150),
        }
    if kind not in {None, "domestic"}:
        raise MappingError("buyer_identity_invalid", "The buyer identity kind is unsupported", "Choose anonymous, domestic, or foreign buyer identity.")
    result = {"identity_kind": "domestic", "buyer": {"tax_id": _tax_id(buyer.get("tax_id") or snapshot.get("buyer_tax_id"), "buyer tax ID"), "legal_name": _text(buyer.get("legal_name") or snapshot.get("buyer_legal_name"), "buyer legal name", 150)}}
    for key, maximum in (("contact_name", 80), ("email", 80), ("address", 100), ("municipality_code", 6), ("province_code", 6), ("purchase_order_number", 20), ("internal_code", 20)):
        value = buyer.get(key) or snapshot.get(f"buyer_{key}")
        if value not in (None, False) and str(value).strip():
            result["buyer"][key] = _text(value, f"buyer {key}", maximum)
    return result


def _simple_buyer(snapshot: dict, *, required: bool = False) -> dict:
    projected = _buyer(snapshot, required=required)
    return projected["buyer"] if projected.get("identity_kind") == "domestic" else projected


def _currency(snapshot: dict) -> tuple[str, dict | None]:
    code = str(snapshot.get("currency") or snapshot.get("currency_code") or "DOP").upper()
    if code == "DOP":
        return "DOP", None
    if code not in FOREIGN_CURRENCIES:
        raise MappingError("currency_unsupported", f"Currency {code} is not supported by Source", "Use DOP or a configured Source foreign currency.")
    rate = _positive_decimal(snapshot.get("exchange_rate"), 4, "exchange rate")
    return "DOP", {"currency_code": code, "exchange_rate": rate}


def _measurement_unit(value) -> str:
    unit = MEASUREMENT_UNITS.get(str(value or "").lower())
    if unit is None:
        raise MappingError("measurement_unit_invalid", "The line measurement unit is not a Source catalog code", "Use a DGII measurement unit code from 1 through 62.")
    return unit


def _line(line: dict, *, document_type: str, adjustment: bool = False) -> dict:
    identifier = _text(line.get("source_line_id") or line.get("id"), "source line ID", 128)
    description = _text(line.get("description") or line.get("name"), "line description", 80)
    treatment = str(line.get("tax_treatment") or "")
    if treatment not in TAX_TREATMENTS:
        raise MappingError("tax_treatment_missing", f"No explicit tax treatment is configured for line {identifier}", "Set the Timbro tax treatment on every line and retry.")
    item_kind = str(line.get("item_kind") or ("service" if line.get("is_service") else "good"))
    if item_kind not in {"good", "service"}:
        raise MappingError("item_kind_invalid", f"Line {identifier} has an invalid good/service indicator", "Choose good or service for every line and retry.")
    result = {
        "source_line_id": identifier,
        "name": description,
        "quantity": _positive_decimal(line.get("quantity"), 2, f"quantity for line {identifier}"),
        "measurement_unit": _measurement_unit(line.get("measurement_unit") or line.get("uom") or "unit"),
        "unit_price": _decimal(line.get("gross_unit_price", line.get("unit_price")), 4, f"unit price for line {identifier}", absolute=adjustment),
        "billing_indicator": {"itbis_18": "1", "itbis_16": "2", "zero_rated": "3", "exempt": "4", "non_billable": "0"}[treatment],
        "goods_or_service_indicator": "2" if item_kind == "service" else "1",
    }
    if result["goods_or_service_indicator"] not in {"1", "2"}:
        raise MappingError("item_kind_invalid", f"Line {identifier} has an invalid good/service indicator", "Choose good or service for every line.")
    if document_type == "41" and result["billing_indicator"] == "0":
        raise MappingError("purchase_line_non_billable", "E41 does not admit non-billable lines", "Use a billable or exempt purchase line and retry.")
    additional = line.get("additional_taxes") or line.get("additional_tax_codes")
    if line.get("additional_tax"):
        additional = list(additional or []) + [line["additional_tax"]]
    if additional:
        if document_type in {"43", "46", "47"}:
            raise MappingError("additional_tax_unsupported", f"Additional taxes are not admitted on E{document_type} lines", "Remove the additional tax from this document family.")
        normalized = []
        for code in additional:
            if isinstance(code, dict):
                code = code.get("kind") or code.get("code")
            if str(code) not in {"legal_tip", "001", "002", "003", "004", "005"}:
                raise MappingError("additional_tax_invalid", "The line additional tax is not supported", "Use legal_tip where the document family admits it.")
            normalized.append("001" if str(code) == "legal_tip" else str(code))
        result["additional_tax_codes"] = normalized
    return result


def _totals(snapshot: dict, *, adjustment: bool = False) -> dict:
    return {
        "net": _decimal(snapshot.get("amount_untaxed", snapshot.get("net")), 2, "untaxed total", absolute=adjustment),
        "tax": _decimal(snapshot.get("amount_tax", snapshot.get("tax")), 2, "tax total", absolute=adjustment),
        "total": _decimal(snapshot.get("amount_total", snapshot.get("total")), 2, "total", absolute=adjustment),
        "non_billable": _decimal(snapshot.get("amount_non_billable", snapshot.get("non_billable", "0.00")), 2, "non-billable total", absolute=adjustment),
    }


def _allocations(snapshot: dict) -> list[dict]:
    allocations = snapshot.get("payment_allocations") or snapshot.get("checkout_allocations") or []
    if not isinstance(allocations, list):
        raise MappingError(
            "payment_allocations_invalid",
            "Payment allocations must be a list",
            "Correct the payment allocation table and retry.",
        )
    grouped: dict[str, Decimal] = {}
    for allocation in allocations:
        method = PAYMENT_METHODS.get(str(allocation.get("method") or allocation.get("payment_method") or "").lower())
        if method is None:
            raise MappingError("payment_method_invalid", "The payment method is not a DGII method 1 through 8", "Map the payment method to a DGII payment code and retry.")
        amount = _decimal(allocation.get("amount"), 2, "payment allocation amount")
        if Decimal(amount) <= 0:
            raise MappingError("payment_allocation_invalid", "Payment allocation amounts must be positive", "Correct the captured allocation and retry.")
        grouped[method] = grouped.get(method, Decimal("0")) + Decimal(amount)
    if len(grouped) > 7:
        raise MappingError(
            "payment_allocations_invalid",
            "A fiscal payment table accepts at most seven DGII payment methods",
            "Correct the payment method table and retry.",
        )
    return [{"method": method, "amount": format(amount.quantize(Decimal("0.01")), "f")} for method, amount in sorted(grouped.items())]


def _payment_type(snapshot: dict, *, optional: bool = False) -> str | None:
    value = snapshot.get("payment_type")
    if value is None:
        value = "2" if snapshot.get("payment_due") else (None if optional else "1")
    value = str(value)
    if value not in {"1", "2", "3"}:
        raise MappingError("payment_type_invalid", "The payment type must be 1, 2, or 3", "Correct the payment terms and retry.")
    if value == "2" and not snapshot.get("payment_due"):
        raise MappingError("payment_due_missing", "Credit payment requires a due date", "Set the payment due date and retry.")
    if value != "2" and snapshot.get("payment_due"):
        raise MappingError("payment_due_unexpected", "Only credit payment accepts a due date", "Use credit payment or clear the due date.")
    return value


def _shared(snapshot: dict, *, adjustment: bool = False, allow_discounts: bool = True, allow_payment_due: bool = True) -> dict:
    result = {}
    if allow_payment_due and snapshot.get("payment_due"):
        result["payment_due_on"] = _date(snapshot["payment_due"], "payment due date")
    if snapshot.get("tax_inclusive_amounts"):
        result["tax_inclusive_amounts"] = str(snapshot["tax_inclusive_amounts"])
    if allow_discounts and snapshot.get("discounts_or_surcharges"):
        result["discounts_or_surcharges"] = snapshot["discounts_or_surcharges"]
    _, foreign = _currency(snapshot)
    if foreign:
        result["foreign_currency"] = foreign
    if snapshot.get("reference_information"):
        result["reference_information"] = snapshot["reference_information"]
    return result


def _sales_snapshot(snapshot: dict, document_type: str, *, project_buyer: bool = True) -> dict:
    adjustment = document_type in {"33", "34"}
    currency, _foreign = _currency(snapshot)
    result = {"currency": currency, **_shared(snapshot, adjustment=adjustment)}
    if project_buyer:
        if adjustment:
            # A note inherits the counterparty requirement of the affected family.
            # E32 can remain anonymous below the threshold; other sales families cannot.
            buyer = _buyer(snapshot, required=snapshot.get("affected_document_type") != "32")
            if buyer.get("identity_kind") == "domestic":
                buyer = {"identity_kind": "domestic", **buyer["buyer"]}
        else:
            buyer = _simple_buyer(snapshot, required=document_type == "31")
        if document_type == "32" and buyer.get("identity_kind") not in {"anonymous", "foreign"}:
            buyer = {"identity_kind": "domestic", **buyer}
        result["buyer"] = buyer
    result.update({
        "income_type": str(snapshot.get("income_type") or "01"),
        "payment_type": _payment_type(snapshot),
        "lines": [_line(line, document_type=document_type, adjustment=adjustment) for line in snapshot.get("lines", [])],
    })
    if not result["lines"]:
        raise MappingError("empty_invoice", f"An E{document_type} document needs at least one line", "Add a line and retry.")
    allocations = _allocations(snapshot)
    if allocations and document_type != "34":
        result["payment_allocations"] = allocations
    return result


def _purchase_snapshot(snapshot: dict) -> dict:
    currency, _foreign = _currency(snapshot)
    result = {"currency": currency, **_shared(snapshot, allow_discounts=False)}
    supplier = snapshot.get("supplier") or {}
    result["supplier"] = {
        "identity_number": _tax_id(supplier.get("identity_number") or snapshot.get("supplier_tax_id"), "supplier identity number"),
        "legal_name": _text(supplier.get("legal_name") or snapshot.get("supplier_legal_name"), "supplier legal name", 150),
        "contact_name": _text(supplier.get("contact_name") or snapshot.get("supplier_contact_name"), "supplier contact name", 80),
        "email": _text(supplier.get("email") or snapshot.get("supplier_email"), "supplier email", 80),
        "address": _text(supplier.get("address") or snapshot.get("supplier_address"), "supplier address", 100),
        "municipality_code": _text(supplier.get("municipality_code") or snapshot.get("supplier_municipality_code"), "supplier municipality code", 6),
        "province_code": _text(supplier.get("province_code") or snapshot.get("supplier_province_code"), "supplier province code", 6),
        "internal_code": _text(supplier.get("internal_code") or snapshot.get("supplier_internal_code"), "supplier internal code", 20),
    }
    result["payment_type"] = _payment_type(snapshot)
    allocations = _allocations(snapshot)
    if allocations:
        result["payment_allocations"] = allocations
    result["lines"] = []
    for line in snapshot.get("lines", []):
        projected = _line(line, document_type="41")
        withholding = line.get("withholding") or {}
        withholding_result = {}
        for key, target in (("itbis_amount", "itbis_amount"), ("itbis_withheld", "itbis_amount"), ("income_tax_amount", "income_tax_amount"), ("income_tax_withheld", "income_tax_amount")):
            value = withholding.get(key) if isinstance(withholding, dict) else None
            if value is None:
                value = line.get(key)
            if value is not None:
                withholding_result[target] = _decimal(value, 2, f"{target} withholding")
        projected["withholding"] = withholding_result
        result["lines"].append(projected)
    if not result["lines"]:
        raise MappingError("empty_invoice", "An E41 document needs at least one line", "Add a line and retry.")
    return result


def _minor_expense_snapshot(snapshot: dict) -> dict:
    currency, _foreign = _currency(snapshot)
    result = {"currency": currency, **_shared(snapshot, allow_discounts=False, allow_payment_due=False)}
    if snapshot.get("payment_type") is not None:
        result["payment_type"] = _payment_type(snapshot, optional=True)
    result["lines"] = [_line(line, document_type="43") for line in snapshot.get("lines", [])]
    for line in result["lines"]:
        if line["billing_indicator"] != "4":
            raise MappingError("minor_expense_tax_invalid", "E43 lines must be exempt", "Use an exempt tax treatment for every E43 line.")
    if not result["lines"]:
        raise MappingError("empty_invoice", "An E43 document needs at least one line", "Add a line and retry.")
    return result


def _special_or_government_or_export(snapshot: dict, document_type: str) -> dict:
    result = _sales_snapshot(snapshot, document_type, project_buyer=False)
    if document_type == "44":
        buyer = snapshot.get("buyer") or {}
        kind = buyer.get("identity_kind") or "domestic"
        if kind == "domestic":
            result["buyer"] = {"identity_kind": "domestic", "tax_id": _tax_id(buyer.get("tax_id") or snapshot.get("buyer_tax_id"), "buyer tax ID"), "legal_name": _text(buyer.get("legal_name") or snapshot.get("buyer_legal_name"), "buyer legal name", 150)}
        elif kind == "foreign_diplomat":
            result["buyer"] = {"identity_kind": "foreign_diplomat", "foreign_identifier": _text(buyer.get("foreign_identifier") or snapshot.get("buyer_foreign_identifier"), "foreign diplomat identifier", 20), "legal_name": _text(buyer.get("legal_name") or snapshot.get("buyer_legal_name"), "foreign diplomat legal name", 150)}
        else:
            raise MappingError("special_regime_buyer_invalid", "E44 requires a domestic or foreign diplomat buyer", "Classify the E44 buyer and retry.")
        for line in result["lines"]:
            if line["billing_indicator"] != "4":
                raise MappingError("special_regime_tax_invalid", "E44 lines must be exempt", "Use an exempt tax treatment for every E44 line.")
        eligibility = snapshot.get("special_regime_basis") or snapshot.get("caller_declared_eligibility")
        if (
            not isinstance(eligibility, dict)
            or eligibility.get("basis_kind") not in SPECIAL_REGIME_BASIS_KINDS
            or not isinstance(eligibility.get("authority_reference"), str)
            or not eligibility["authority_reference"].strip()
        ):
            raise MappingError(
                "special_regime_eligibility_missing",
                "E44 requires a caller-declared legal basis",
                "Set the E44 legal basis and authority reference before retrying.",
            )
        result["caller_declared_eligibility"] = dict(eligibility)
        result["caller_declared_eligibility"]["authority_reference"] = eligibility["authority_reference"].strip()
    elif document_type == "45":
        government_buyer = _buyer(snapshot, required=True)
        result["government_customer"] = government_buyer.get("buyer", government_buyer)
        entity_kind = snapshot.get("government_entity_kind")
        authority = snapshot.get("government_authority_reference")
        if entity_kind not in GOVERNMENT_KINDS or not isinstance(authority, str) or not authority.strip():
            raise MappingError("government_eligibility_invalid", "E45 needs an explicit government classification and authority reference", "Complete the government eligibility fields and retry.")
        result["government_eligibility"] = {"entity_kind": entity_kind, "authority_reference": authority.strip()}
    else:
        buyer = snapshot.get("buyer") or {}
        result["export_customer"] = {
            "identity_kind": "foreign",
            "foreign_identifier": _text(buyer.get("foreign_identifier") or snapshot.get("buyer_foreign_identifier"), "export customer identifier", 20),
            "legal_name": _text(buyer.get("legal_name") or snapshot.get("buyer_legal_name"), "export customer legal name", 150),
        }
        eligibility = snapshot.get("export_eligibility")
        if eligibility is None:
            eligibility = {
                "exporter_kind": snapshot.get("exporter_kind"),
                "authority_reference": snapshot.get("export_authority_reference"),
            }
        if (
            not isinstance(eligibility, dict)
            or eligibility.get("exporter_kind") not in {"national_exporter", "free_zone_business"}
            or not isinstance(eligibility.get("authority_reference"), str)
            or not eligibility["authority_reference"].strip()
        ):
            raise MappingError(
                "export_eligibility_invalid",
                "E46 requires an explicit exporter classification and authority reference",
                "Set the E46 exporter classification and authority reference before retrying.",
            )
        result["export_eligibility"] = dict(eligibility)
        result["export_eligibility"]["authority_reference"] = eligibility["authority_reference"].strip()
    return result


def _foreign_payment_snapshot(snapshot: dict) -> dict:
    currency, _foreign = _currency(snapshot)
    result = {"currency": currency, **_shared(snapshot, allow_discounts=False)}
    result.pop("tax_inclusive_amounts", None)
    if snapshot.get("payment_type") is not None:
        result["payment_type"] = _payment_type(snapshot, optional=True)
    allocations = _allocations(snapshot)
    if allocations:
        result["payment_allocations"] = allocations
    payee = snapshot.get("foreign_payee") or {}
    result["foreign_payee"] = {
        "foreign_identifier": _text(payee.get("foreign_identifier") or snapshot.get("buyer_foreign_identifier"), "foreign payee identifier", 20),
        "legal_name": _text(payee.get("legal_name") or snapshot.get("buyer_legal_name"), "foreign payee legal name", 150),
    }
    result["withholding_basis"] = snapshot.get("withholding_basis") or {"basis_kind": "dominican_source_income", "authority_reference": _text(snapshot.get("withholding_authority_reference"), "withholding authority reference", 200)}
    result["lines"] = []
    for line in snapshot.get("lines", []):
        projected = _line(line, document_type="47")
        if projected["billing_indicator"] != "4":
            raise MappingError("foreign_payment_tax_invalid", "E47 lines must be exempt", "Use an exempt tax treatment for every E47 line.")
        projected["income_tax_withheld"] = _decimal(line.get("income_tax_withheld", line.get("income_tax_amount", "0.00")), 2, "income-tax withholding")
        result["lines"].append(projected)
    if not result["lines"]:
        raise MappingError("empty_invoice", "An E47 document needs at least one line", "Add a line and retry.")
    return result


def _action(snapshot: dict, document_type: str) -> dict:
    if document_type not in {"33", "34"}:
        return {"kind": "issue"}
    affected = snapshot.get("affected_operation_id")
    if not affected or not UUID_RE.fullmatch(str(affected)):
        raise MappingError("affected_operation_missing", "An adjustment requires the original accepted Timbro operation", "Link this note to the accepted original operation and retry.")
    original_id = snapshot.get("original_source_id") or snapshot.get("affected_source_id")
    original_version = snapshot.get("original_source_version") or snapshot.get("affected_source_version")
    if not original_id or original_version is None:
        raise MappingError("original_source_missing", "An adjustment requires the original Source id and version", "Retain the original Source identity on the adjustment and retry.")
    correction = str(snapshot.get("adjustment_correction") or ("cancel" if document_type == "34" else "correct_amounts"))
    allowed = {"33": {"correct_text", "correct_amounts"}, "34": {"cancel", "correct_text", "correct_amounts"}}[document_type]
    if correction not in allowed:
        raise MappingError("adjustment_correction_invalid", "The adjustment correction is not admitted for this document type", "Choose a supported correction and retry.")
    return {
        "kind": "debit_note" if document_type == "33" else "credit_note",
        "correction": correction,
        "affected_fiscal_operation_id": str(affected),
        "original_source": {"id": str(original_id), "version": str(original_version)},
        "reason": _text(snapshot.get("adjustment_reason"), "adjustment reason", 90),
    }


def build_issue_request(snapshot: dict, *, numbering_mode: str = "central") -> dict:
    """Build one task-oriented Source ``POST /v1/fiscal-operations`` body."""
    if numbering_mode not in {"central", "external"}:
        raise MappingError("invalid_numbering_mode", "Unknown numbering mode", "Choose central or external numbering.")
    document_type = _document_type(snapshot)
    source_id = _text(snapshot.get("source_id"), "source id", 128)
    source_version = _text(snapshot.get("source_version"), "source version", 128)
    numbering = {"kind": "central_assignment"}
    if numbering_mode == "external":
        number = str(snapshot.get("external_fiscal_number") or "")
        if not re.fullmatch(rf"E{document_type}[0-9]{{10}}", number):
            raise MappingError("external_number_invalid", f"External E{document_type} fiscal number has the wrong format", f"Use E{document_type} followed by exactly ten digits.")
        expiry = snapshot.get("sequence_expires_on")
        if document_type in EXPIRY_REQUIRED_DOCUMENT_TYPES and not expiry:
            raise MappingError("sequence_expiry_missing", f"External E{document_type} numbering requires a sequence expiry date", "Enter the approved sequence expiry date and retry.")
        if document_type in EXPIRY_FORBIDDEN_DOCUMENT_TYPES and expiry:
            raise MappingError("sequence_expiry_forbidden", f"External E{document_type} numbering does not accept a sequence expiry date", "Clear the sequence expiry date and retry.")
        numbering = {"kind": "external_assignment", "fiscal_number": number}
        if expiry:
            numbering["sequence_expires_on"] = _date(expiry, "sequence expiry date")
    if document_type in {"31", "32", "33", "34"}:
        snapshot_body = _sales_snapshot(snapshot, document_type)
    elif document_type == "41":
        snapshot_body = _purchase_snapshot(snapshot)
    elif document_type == "43":
        snapshot_body = _minor_expense_snapshot(snapshot)
    elif document_type in {"44", "45", "46"}:
        snapshot_body = _special_or_government_or_export(snapshot, document_type)
    else:
        snapshot_body = _foreign_payment_snapshot(snapshot)
    return {
        "id": source_id,
        "version": source_version,
        "printed_representation_profile": snapshot.get("printed_representation_profile") or ("receipt_80mm" if document_type in {"31", "32", "41", "43"} else "a4"),
        "numbering_instruction": numbering,
        "action": _action(snapshot, document_type),
        "document": {"kind": f"type{document_type}", "snapshot": snapshot_body},
    }

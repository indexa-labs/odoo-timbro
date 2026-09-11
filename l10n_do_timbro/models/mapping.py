# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Pure Odoo-to-Timbro Source sales and adjustment mapping."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation


class MappingError(ValueError):
    """A move cannot be represented by the reviewed Source contract."""

    def __init__(self, code: str, message: str, action: str):
        super().__init__(message)
        self.code = code
        self.action = action


SUPPORTED_DOCUMENT_TYPES = {"31", "32", "33", "34", "44", "45", "46"}
TAX_TREATMENTS = {"itbis_18", "itbis_16", "zero_rated", "exempt", "non_billable"}
FOREIGN_CURRENCIES = {
    "BRL", "CAD", "CHF", "CHY", "XDR", "DKK", "EUR", "GBP", "JPY", "NOK",
    "SCP", "SEK", "USD", "VEF", "HTG", "MXN", "COP",
}
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
EXPIRY_REQUIRED_DOCUMENT_TYPES = {"31", "33", "44", "45", "46"}
EXPIRY_FORBIDDEN_DOCUMENT_TYPES = {"32", "34"}
PAYMENT_METHODS = {"1", "2", "3", "4", "5", "6", "7", "8"}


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


def _positive_decimal(value, places: int, field: str, *, integer_digits: int = 16) -> str:
    result = _decimal(value, places, field)
    number = Decimal(result)
    if number <= 0:
        raise MappingError("non_positive_decimal", f"{field} must be greater than zero", f"Correct {field} and retry.")
    if len(result.split(".", 1)[0]) > integer_digits:
        raise MappingError("decimal_range", f"{field} has too many integer digits", f"Correct {field} and retry.")
    return result


def _bounded_text(value, field: str, maximum: int) -> str:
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
        raise MappingError("invalid_date", f"{field} is not a valid Source date", f"Use the day-month-year date format for {field} and retry.") from exc
    return result


def _sequence_expiry(value) -> str:
    result = _date(value, "sequence expiry date")
    if not re.fullmatch(r"[0-9]{2}-[0-9]{2}-[0-9]{4}", result):
        raise MappingError("sequence_expiry_invalid", "The sequence expiry date is not a valid Source date", "Use the day-month-year date format and retry.")
    return result


def _document_type(snapshot: dict) -> str:
    document_type = str(snapshot.get("document_type") or "32")
    if document_type not in SUPPORTED_DOCUMENT_TYPES:
        raise MappingError("document_type_unknown", f"E{document_type} is not supported by this connector", "Choose a supported Dominican electronic document type.")
    return document_type


def _datetime(value, field: str) -> str:
    if not value:
        raise MappingError("missing_datetime", f"{field} is required", f"Set {field} and retry.")
    result = value.strftime("%d-%m-%Y %H:%M:%S") if hasattr(value, "strftime") else str(value)
    try:
        datetime.strptime(result, "%d-%m-%Y %H:%M:%S")
    except (TypeError, ValueError) as exc:
        raise MappingError("invalid_datetime", f"{field} is not a valid Source timestamp", f"Use day-month-year plus time for {field} and retry.") from exc
    return result


def _advanced_issuer(snapshot: dict) -> dict:
    issuer = snapshot.get("issuer") or {}
    required = {
        "tax_id": issuer.get("tax_id") or snapshot.get("issuer_tax_id"),
        "legal_name": issuer.get("legal_name") or snapshot.get("issuer_legal_name"),
        "commercial_name": issuer.get("commercial_name") or snapshot.get("issuer_commercial_name"),
        "address": issuer.get("address") or snapshot.get("issuer_address"),
        "municipality_code": issuer.get("municipality_code") or snapshot.get("issuer_municipality_code"),
        "province_code": issuer.get("province_code") or snapshot.get("issuer_province_code"),
        "phone": issuer.get("phone") or snapshot.get("issuer_phone"),
        "email": issuer.get("email") or snapshot.get("issuer_email"),
        "website": issuer.get("website") or snapshot.get("issuer_website"),
        "seller_code": issuer.get("seller_code") or snapshot.get("issuer_seller_code"),
        "sales_zone": issuer.get("sales_zone") or snapshot.get("issuer_sales_zone"),
    }
    missing = [field for field, value in required.items() if not value]
    if missing:
        raise MappingError("issuer_identity_incomplete", "The advanced document issuer is missing: " + ", ".join(missing), "Complete the Timbro issuer fields on the company and retry.")
    result = {}
    for key, value in required.items():
        if key == "tax_id":
            normalized = re.sub(r"[- ]", "", str(value))
            if not re.fullmatch(r"[0-9]{9}(?:[0-9]{2})?", normalized):
                raise MappingError("issuer_identity_invalid", "The issuer tax ID is not a Dominican RNC or cedula", "Correct the company VAT and retry.")
            result[key] = normalized
        elif key in {"municipality_code", "province_code"}:
            normalized = str(value)
            if not re.fullmatch(r"[0-9]{6}", normalized):
                raise MappingError("issuer_location_invalid", f"The issuer {key} is not a six-digit Source code", f"Correct the company {key} and retry.")
            result[key] = normalized
        elif key == "phone":
            normalized = str(value)
            if not re.fullmatch(r"[0-9]{3}-[0-9]{3}-[0-9]{4}", normalized):
                raise MappingError("issuer_phone_invalid", "The issuer phone must use the Source phone format", "Use NNN-NNN-NNNN for the company phone and retry.")
            result[key] = normalized
        elif key == "email":
            normalized = str(value)
            if len(normalized) > 80 or re.search(r"\s", normalized) or not re.fullmatch(r"[^@]+@[^@]+\.[^@]+", normalized):
                raise MappingError("issuer_email_invalid", "The issuer email is not a valid Source email", "Correct the company email and retry.")
            result[key] = normalized
        else:
            limits = {"legal_name": 150, "commercial_name": 150, "address": 100, "website": 50, "seller_code": 60, "sales_zone": 20}
            result[key] = _bounded_text(value, f"issuer {key}", limits[key])
    if snapshot.get("internal_invoice_number"):
        result["internal_invoice_number"] = _bounded_text(snapshot["internal_invoice_number"], "internal invoice number", 20)
    if snapshot.get("internal_order_number") is not None:
        order_number = str(snapshot["internal_order_number"])
        if not re.fullmatch(r"[0-9]{1,20}", order_number):
            raise MappingError("internal_order_number_invalid", "The internal order number must contain at most 20 digits", "Correct the order number and retry.")
        result["internal_order_number"] = order_number
    return result


def _advanced_buyer(snapshot: dict, document_type: str) -> dict:
    buyer = snapshot.get("buyer") or {}
    kind = buyer.get("identity_kind")
    if document_type == "44":
        if kind == "domestic":
            domestic = _domestic_buyer(snapshot)
            return {"identity_kind": "domestic", "tax_id": domestic["tax_id"], "legal_name": domestic["legal_name"]}
        if kind == "foreign_diplomat":
            identifier = buyer.get("foreign_identifier") or snapshot.get("buyer_foreign_identifier")
            legal_name = buyer.get("legal_name") or snapshot.get("buyer_legal_name")
            if not identifier or not legal_name:
                raise MappingError("buyer_identity_missing", "A foreign diplomat buyer needs an identifier and legal name", "Set the E44 customer foreign identifier and name before retrying.")
            return {"identity_kind": "foreign_diplomat", "foreign_identifier": _bounded_text(identifier, "foreign diplomat identifier", 20), "legal_name": _bounded_text(legal_name, "foreign diplomat legal name", 150)}
        raise MappingError("special_regime_buyer_invalid", "E44 requires a domestic taxpayer or foreign diplomat buyer", "Classify the customer as domestic or foreign diplomat and retry.")
    if kind != "foreign":
        raise MappingError("export_buyer_invalid", "E46 requires an explicitly identified foreign customer", "Set the customer country outside the Dominican Republic and provide its foreign identifier.")
    identifier = buyer.get("foreign_identifier") or snapshot.get("buyer_foreign_identifier")
    legal_name = buyer.get("legal_name") or snapshot.get("buyer_legal_name")
    if not identifier or not legal_name:
        raise MappingError("buyer_identity_missing", "An export customer needs a foreign identifier and legal name", "Set the export customer foreign identifier and name before retrying.")
    return {"identity_kind": "foreign", "foreign_identifier": _bounded_text(identifier, "export customer identifier", 20), "legal_name": _bounded_text(legal_name, "export customer legal name", 150)}


def _advanced_line(line: dict, document_type: str) -> dict:
    source_line_id = str(line.get("source_line_id") or "")
    name = str(line.get("description") or line.get("name") or "")
    measurement_unit = str(line.get("measurement_unit") or "")
    if not source_line_id or not name or not measurement_unit:
        raise MappingError("line_identity_incomplete", "An advanced document line needs an ID, description, and measurement unit", "Complete the line description and Timbro measurement unit, then retry.")
    source_line_id = _bounded_text(source_line_id, "source line ID", 128)
    name = _bounded_text(name, "line name", 80)
    if not re.fullmatch(r"[1-9]|[1-5][0-9]|6[0-2]", measurement_unit):
        raise MappingError("measurement_unit_invalid", "The line measurement unit is not a Source code", "Use a measurement unit code from 1 through 62 and retry.")
    treatment = line.get("tax_treatment")
    if treatment not in TAX_TREATMENTS:
        raise MappingError("tax_treatment_missing", f"No explicit Timbro tax treatment is configured for line {source_line_id}", "Set the tax treatment on every invoice tax and retry.")
    item_kind = line.get("item_kind", "good")
    goods_or_service = "2" if item_kind == "service" else "1"
    result = {
        "source_line_id": source_line_id,
        "name": name,
        "quantity": _positive_decimal(line.get("quantity"), 2, "quantity"),
        "measurement_unit": measurement_unit,
        "unit_price": _decimal(line.get("gross_unit_price", line.get("unit_price")), 4, "unit price"),
        "goods_or_service_indicator": goods_or_service,
    }
    if document_type == "44":
        if treatment != "exempt":
            raise MappingError("special_regime_tax_mismatch", "E44 lines must be explicitly exempt", "Use an exempt tax treatment for every E44 line and retry.")
        codes = line.get("additional_tax_codes") or []
        if line.get("additional_tax") == "legal_tip" and not codes:
            raise MappingError("special_regime_additional_tax_ambiguous", "E44 legal tip requires its explicit additional-tax code", "Classify the line with official E44 additional-tax code 001 and retry.")
        if len(codes) > 2 or any(str(code) not in {"001", "002", "003", "004", "005"} for code in codes):
            raise MappingError("special_regime_additional_tax_invalid", "E44 additional tax codes must contain one or two official values from 001 through 005", "Correct the E44 additional-tax classification and retry.")
        result.update({"billing_indicator": "4"})
        if codes:
            result["additional_tax_codes"] = [str(code) for code in codes]
        return result
    if line.get("additional_tax"):
        raise MappingError("export_additional_tax_unsupported", "E46 has no additional-tax line representation", "Remove the additional tax from the export line and retry.")
    if treatment != "zero_rated":
        raise MappingError("export_tax_treatment_unsupported", "E46 admits only the explicit zero-rated billing treatment", "Classify every E46 line as zero-rated and retry.")
    result["billing_indicator"] = "3"
    return result


def _advanced_issue_request(snapshot: dict, document_type: str, numbering_instruction: dict) -> dict:
    currency = _currency(snapshot)
    income_type = str(snapshot.get("income_type") or "01")
    if income_type not in {"01", "02", "03", "04", "05", "06"}:
        raise MappingError("income_type_invalid", "The advanced document income type is not supported", "Choose an income type from 01 through 06 and retry.")
    payment_type = str(snapshot.get("payment_type") or ("2" if snapshot.get("payment_due") else "1"))
    if payment_type not in {"1", "2", "3"}:
        raise MappingError("payment_type_invalid", "The advanced document payment type is not supported", "Choose payment type 1, 2, or 3 and retry.")
    if payment_type == "2" and not snapshot.get("payment_due"):
        raise MappingError("payment_due_missing", "Credit payment requires a payment due date", "Set the invoice payment due date and retry.")
    if payment_type != "2" and snapshot.get("payment_due"):
        raise MappingError("payment_due_unexpected", "Only credit payment type accepts a payment due date", "Use credit payment type or clear the payment due date and retry.")
    source_record_id = _bounded_text(snapshot.get("source_record_id"), "source record ID", 128)
    try:
        source_revision = int(snapshot.get("source_revision", 1))
    except (TypeError, ValueError) as exc:
        raise MappingError("source_revision_invalid", "The source revision is not an integer", "Use a positive source revision and retry.") from exc
    if not 1 <= source_revision <= 2_147_483_647:
        raise MappingError("source_revision_invalid", "The source revision is outside the Source range", "Use a positive source revision and retry.")
    intent = {
        "schema_version": f"timbro.fiscal-intent.type{document_type}.v2",
        "document_type": document_type,
        "currency": "DOP",
        "issued_on": _date(snapshot.get("issued_on"), "invoice date"),
        "signed_at": _datetime(snapshot.get("signed_at"), "signing timestamp"),
        "issuer": _advanced_issuer(snapshot),
        "income_type": income_type,
        "payment_type": payment_type,
        "lines": [_advanced_line(line, document_type) for line in snapshot.get("lines", [])],
    }
    if not intent["lines"]:
        raise MappingError("empty_invoice", f"An E{document_type} document needs at least one line", "Add a line and retry.")
    if currency["kind"] == "foreign":
        intent["foreign_currency"] = {"currency_code": currency["currency_code"], "exchange_rate": currency["exchange_rate"]}
    if snapshot.get("payment_due"):
        intent["payment_due_on"] = _date(snapshot["payment_due"], "payment due date")
    if snapshot.get("payment_allocations"):
        allocations = snapshot["payment_allocations"]
        if not isinstance(allocations, list) or len(allocations) > 7:
            raise MappingError("payment_allocations_invalid", "Payment allocations must contain at most seven entries", "Correct the payment allocation table and retry.")
        normalized_allocations = []
        for index, allocation in enumerate(allocations):
            if not isinstance(allocation, dict) or str(allocation.get("method")) not in PAYMENT_METHODS:
                raise MappingError("payment_method_invalid", f"Payment allocation {index + 1} has an unsupported method", "Use a payment method from 1 through 8 and retry.")
            normalized_allocations.append({
                "method": str(allocation["method"]),
                "amount": _positive_decimal(allocation.get("amount"), 2, f"payment allocation {index + 1} amount"),
            })
        intent["payment_allocations"] = normalized_allocations
    if document_type == "44":
        intent["buyer"] = _advanced_buyer(snapshot, document_type)
        basis = snapshot.get("special_regime_basis_kind") or snapshot.get("basis_kind")
        authority = snapshot.get("special_regime_authority_reference") or snapshot.get("authority_reference")
        if basis not in {"special_law", "ratified_contract", "ratified_agreement"} or not authority:
            raise MappingError("special_regime_eligibility_missing", "E44 needs an explicit legal basis and authority reference", "Set the E44 special-regime basis and authority reference, then retry.")
        intent["caller_declared_eligibility"] = {"basis_kind": basis, "authority_reference": str(authority)}
    else:
        intent["export_customer"] = _advanced_buyer(snapshot, document_type)
        exporter_kind = snapshot.get("exporter_kind")
        authority = snapshot.get("export_authority_reference") or snapshot.get("authority_reference")
        if exporter_kind not in {"national_exporter", "free_zone_business"} or not authority:
            raise MappingError("export_eligibility_missing", "E46 needs an explicit exporter classification and authority reference", "Set the E46 exporter classification and authority reference, then retry.")
        intent["export_eligibility"] = {"exporter_kind": exporter_kind, "authority_reference": str(authority)}
    canonical = json.dumps(intent, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return {
        "source_record_id": source_record_id,
        "source_revision": source_revision,
        "source_content_sha256": hashlib.sha256(canonical).hexdigest(),
        "printed_representation_profile": "a4",
        "numbering_instruction": numbering_instruction,
        "intent": intent,
    }


def _currency(snapshot: dict) -> dict:
    value = snapshot.get("currency")
    code = value if isinstance(value, str) else (value or {}).get("currency_code")
    if code == "DOP":
        return {"kind": "dop"}
    if code not in FOREIGN_CURRENCIES:
        raise MappingError("unsupported_currency", "This currency is not admitted by the Timbro Source contract", "Use DOP or a supported foreign currency with an Odoo exchange rate.")
    rate = snapshot.get("exchange_rate")
    if rate is None and isinstance(value, dict):
        rate = value.get("exchange_rate")
    if rate is None:
        raise MappingError("exchange_rate_missing", "A foreign currency needs an exchange rate", "Set the Odoo currency rate and retry.")
    normalized_rate = _positive_decimal(rate, 4, "exchange rate", integer_digits=3)
    return {"kind": "foreign", "currency_code": code, "exchange_rate": normalized_rate}


def _domestic_buyer(snapshot: dict) -> dict:
    buyer = snapshot.get("buyer") or {}
    tax_id = buyer.get("tax_id") or snapshot.get("buyer_tax_id")
    legal_name = buyer.get("legal_name") or snapshot.get("buyer_legal_name")
    if not tax_id or not legal_name:
        raise MappingError("buyer_identity_missing", "A taxpayer document needs the buyer tax ID and legal name", "Set the customer VAT and name before retrying.")
    tax_id = re.sub(r"[- ]", "", str(tax_id))
    if not re.fullmatch(r"[0-9]{9}(?:[0-9]{2})?", tax_id):
        raise MappingError("buyer_identity_invalid", "The buyer tax ID is not a Dominican RNC or cedula", "Correct the customer VAT and retry.")
    result = {"tax_id": tax_id, "legal_name": str(legal_name)}
    for key in ("contact_name", "email", "address"):
        if buyer.get(key):
            result[key] = str(buyer[key])
    return result


def _consumer_buyer(snapshot: dict) -> dict:
    buyer = snapshot.get("buyer") or {}
    kind = buyer.get("identity_kind") or snapshot.get("buyer_kind")
    if not kind:
        kind = "domestic" if buyer.get("tax_id") or snapshot.get("buyer_tax_id") else "anonymous"
    if kind == "anonymous":
        return {"identity_kind": "anonymous"}
    if kind == "domestic":
        return {"identity_kind": "domestic", "buyer": _domestic_buyer(snapshot)}
    if kind == "foreign":
        identifier = buyer.get("foreign_identifier") or snapshot.get("buyer_foreign_identifier")
        legal_name = buyer.get("legal_name") or snapshot.get("buyer_legal_name")
        if not identifier or not legal_name:
            raise MappingError("buyer_identity_missing", "A foreign consumer needs an identifier and legal name", "Set the customer foreign identifier and name before retrying.")
        return {"identity_kind": "foreign", "foreign_identifier": str(identifier), "legal_name": str(legal_name)}
    raise MappingError("buyer_identity_invalid", "The buyer identity class is unsupported", "Choose anonymous, domestic, or foreign buyer identity.")


def _line(line: dict, *, adjustment: bool) -> dict:
    treatment = line.get("tax_treatment")
    if treatment not in TAX_TREATMENTS:
        raise MappingError("tax_treatment_missing", f"No explicit Timbro tax treatment is configured for line {line.get('source_line_id')}", "Set the tax treatment on every invoice tax and retry.")
    tip = line.get("additional_tax")
    if tip == "voluntary_tip":
        raise MappingError("voluntary_tip_unsupported", "Voluntary tips are not a legal additional tax in the Source contract", "Remove the voluntary tip or await an approved Source tip extension.")
    result = {
        "source_line_id": str(line["source_line_id"]),
        "description": str(line.get("description") or ""),
        "item_kind": line.get("item_kind", "good"),
        "measurement_unit": line.get("measurement_unit", "unit"),
        "quantity": _decimal(line.get("quantity"), 2, "quantity", absolute=adjustment),
        "unit_price": _decimal(line.get("gross_unit_price", line.get("unit_price")), 4, "tax-inclusive unit price", absolute=adjustment),
        "tax_treatment": treatment,
    }
    if tip == "legal_tip":
        result["additional_taxes"] = ["legal_tip"]
    return result


def _sale(snapshot: dict, document_type: str) -> dict:
    adjustment = document_type in {"33", "34"}
    currency = _currency(snapshot)
    lines = [_line(line, adjustment=adjustment) for line in snapshot.get("lines", [])]
    if not lines:
        raise MappingError("empty_invoice", f"An E{document_type} document needs at least one line", "Add a line and retry.")
    if currency["kind"] == "foreign" and any(line.get("additional_tax") == "legal_tip" for line in snapshot.get("lines", [])):
        raise MappingError("legal_tip_foreign_currency", "Legal tip is not supported for foreign-currency Source sales", "Use DOP for legal-tip documents or remove the legal tip and retry.")
    if snapshot.get("withholding") or snapshot.get("withholdings"):
        raise MappingError("withholding_unsupported", "The common Source sales contract has no withholding representation", "Remove withholding from this mapping or await the reviewed Source withholding schema.")
    payment_terms = {"terms": "cash"}
    if snapshot.get("payment_due"):
        payment_terms = {"terms": "credit", "due_on": _date(snapshot["payment_due"], "payment due date")}
    return {
        "currency": currency,
        "declared_totals": {
            "net": _decimal(snapshot.get("amount_untaxed"), 2, "untaxed total", absolute=adjustment),
            "non_billable": _decimal(snapshot.get("amount_non_billable", "0.00"), 2, "non-billable total", absolute=adjustment),
            "tax": _decimal(snapshot.get("amount_tax"), 2, "tax total", absolute=adjustment),
            "total": _decimal(snapshot.get("amount_total"), 2, "total", absolute=adjustment),
        },
        "internal_invoice_number": snapshot.get("internal_invoice_number") or None,
        "internal_order_number": str(snapshot["internal_order_number"]),
        "lines": lines,
        "payment_terms": payment_terms,
    }


def _source_document(snapshot: dict, document_type: str) -> dict:
    if document_type in {"33", "34"}:
        family_type = snapshot.get("affected_document_type")
        if family_type == "31":
            return {"kind": "domestic_taxpayer", "buyer": _domestic_buyer(snapshot), "sale": _sale(snapshot, document_type)}
        if family_type == "45":
            authority_reference = snapshot.get("affected_government_authority_reference")
            if not authority_reference:
                raise MappingError("government_authority_missing", "A government correction needs the accepted government's authority reference", "Keep the original E45 authority reference and retry.")
            entity_kind = snapshot.get("affected_government_entity_kind") or "central_government"
            if entity_kind not in {"central_government", "decentralized_or_autonomous", "social_security", "other_noncommercial_government"}:
                raise MappingError("government_entity_invalid", "The accepted government entity classification is unsupported", "Correct the original E45 government classification before retrying.")
            return {"kind": "government", "buyer": _domestic_buyer(snapshot), "eligibility": {"entity_kind": entity_kind, "authority_reference": str(authority_reference)}, "sale": _sale(snapshot, document_type)}
        if family_type not in {"32", None}:
            raise MappingError("affected_document_family_unsupported", "The accepted operation's document family cannot be represented by the common Source correction contract", "Link this note to an accepted E31, E32, or E45 operation and retry.")
    if document_type == "31":
        return {"kind": "domestic_taxpayer", "buyer": _domestic_buyer(snapshot), "sale": _sale(snapshot, document_type)}
    if document_type == "45":
        buyer = _domestic_buyer(snapshot)
        entity_kind = snapshot.get("government_entity_kind") or "central_government"
        authority_reference = snapshot.get("government_authority_reference")
        if not authority_reference:
            raise MappingError("government_authority_missing", "A government invoice needs an authority reference", "Set the government eligibility reference before retrying.")
        if entity_kind not in {"central_government", "decentralized_or_autonomous", "social_security", "other_noncommercial_government"}:
            raise MappingError("government_entity_invalid", "The government entity classification is unsupported", "Choose the reviewed government entity classification.")
        return {"kind": "government", "buyer": buyer, "eligibility": {"entity_kind": entity_kind, "authority_reference": str(authority_reference)}, "sale": _sale(snapshot, document_type)}
    return {"kind": "consumer", "buyer": _consumer_buyer(snapshot), "sale": _sale(snapshot, document_type)}


def build_issue_request(snapshot: dict, *, numbering_mode: str = "central") -> dict:
    """Build the common Source ``fiscalDocuments.issue`` request."""
    if numbering_mode not in {"central", "external"}:
        raise MappingError("invalid_numbering_mode", "Unknown numbering mode", "Choose central numbering.")
    document_type = _document_type(snapshot)
    external_number = snapshot.get("external_fiscal_number")
    if numbering_mode == "external" and not external_number:
        raise MappingError("external_number_missing", "External numbering requires an explicit fiscal number", "Enter the approved e-NCF in the advanced document field or use central numbering.")
    if numbering_mode == "external" and not re.fullmatch(rf"E{document_type}[0-9]{{10}}", str(external_number)):
        raise MappingError("external_number_invalid", f"External E{document_type} fiscal number has the wrong format", f"Use E{document_type} followed by exactly ten digits.")
    sequence_expiry = snapshot.get("sequence_expires_on")
    if numbering_mode == "external" and document_type in EXPIRY_REQUIRED_DOCUMENT_TYPES and not sequence_expiry:
        raise MappingError("sequence_expiry_missing", f"External E{document_type} numbering requires a sequence expiry date", "Enter the approved sequence expiry date and retry.")
    if numbering_mode == "external" and document_type in EXPIRY_FORBIDDEN_DOCUMENT_TYPES and sequence_expiry:
        raise MappingError("sequence_expiry_forbidden", f"External E{document_type} numbering does not accept a sequence expiry date", "Clear the sequence expiry date and retry.")
    if numbering_mode == "external" and sequence_expiry:
        sequence_expiry = _sequence_expiry(sequence_expiry)
    numbering_instruction = {"kind": "central_assignment"}
    if numbering_mode == "external":
        numbering_instruction = {
            "kind": "external_assignment",
            "fiscal_number": str(external_number),
            "sequence_expires_on": sequence_expiry,
        }
    if document_type in {"44", "46"}:
        return _advanced_issue_request(snapshot, document_type, numbering_instruction)
    action = {"kind": "issue"}
    if document_type in {"33", "34"}:
        affected = snapshot.get("affected_operation_id")
        if not affected or not UUID_RE.fullmatch(str(affected)):
            raise MappingError("affected_operation_missing", "An adjustment requires the original accepted Timbro operation", "Post the original fiscal document successfully and retry this adjustment.")
        reason = str(snapshot.get("adjustment_reason") or "")
        if not reason.strip() or len(reason) > 90:
            raise MappingError("adjustment_reason_invalid", "An adjustment needs a nonblank reason of at most 90 characters", "Enter the legal adjustment reason and retry.")
        corrections = {"33": {"correct_text", "correct_amounts"}, "34": {"cancel", "correct_text", "correct_amounts"}}
        correction = snapshot.get("adjustment_correction") or "correct_amounts"
        if correction not in corrections[document_type]:
            raise MappingError("adjustment_correction_invalid", "The adjustment correction is not admitted for this document type", "Choose a supported adjustment correction and retry.")
        if document_type == "34" and correction == "correct_text" and _decimal(snapshot.get("amount_total"), 2, "total", absolute=True) != "0.00":
            raise MappingError("credit_text_correction_nonzero", "An E34 text correction must declare a zero total", "Set the credit-note total to exactly zero or choose an amounts correction.")
        action = {"kind": "debit_note" if document_type == "33" else "credit_note", "affected_fiscal_operation_id": str(affected), "correction": correction, "reason": reason}
    return {
        "action": action,
        "document": _source_document(snapshot, document_type),
        "printed_representation_profile": "a4",
        "numbering_instruction": numbering_instruction,
        "source_record_id": str(snapshot["source_record_id"]),
        "source_revision": int(snapshot.get("source_revision", 1)),
    }

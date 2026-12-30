# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

# `_lt` only marks text for extraction; the Odoo layer translates it with `env._` (see `mapping_error_text`).
# pylint: disable=prefer-env-translation

"""Validate the values of an Odoo snapshot and normalize them for the Invoice API."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .errors import MappingError, _lt

SUPPORTED_DOCUMENT_TYPES = frozenset({"31", "32", "33", "34", "41", "43", "44", "45", "46", "47"})
PURCHASE_DOCUMENT_TYPES = frozenset({"41", "43", "47"})
ADJUSTMENT_DOCUMENT_TYPES = frozenset({"33", "34"})
CONTINGENCY_E_TO_B_PREFIX = {
    "31": "B01",
    "32": "B02",
    "33": "B03",
    "34": "B04",
    "44": "B14",
    "45": "B15",
    "46": "B16",
}
# Formato e-CF item fields 26-34: every type but E43 and E47 states a line's discounts and surcharges.
LINE_ADJUSTMENT_DOCUMENT_TYPES = SUPPORTED_DOCUMENT_TYPES - {"43", "47"}
# Sales e-CF that a credit or debit note can correct.
CORRECTABLE_SALE_DOCUMENT_TYPES = frozenset({"31", "32", "44", "45", "46"})
# Purchase e-CF the business issues itself that a credit note (E34) annuls in full. Timbro restates no withholding or
# counterparty on an E34, so a Comprobante de Compras (E41) or para Pagos al Exterior (E47) stays out.
ANNULLABLE_PURCHASE_DOCUMENT_TYPES = frozenset({"43"})
FOREIGN_CURRENCIES = frozenset(
    {
        "BRL",
        "CAD",
        "CHF",
        "CHY",
        "XDR",
        "DKK",
        "EUR",
        "GBP",
        "JPY",
        "NOK",
        "SCP",
        "SEK",
        "USD",
        "VEF",
        "HTG",
        "MXN",
        "COP",
    }
)
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# DGII IndicadorFacturacion of each tax treatment, and the Invoice API tax kind of each indicator.
BILLING_INDICATORS = {"itbis_18": "1", "itbis_16": "2", "zero_rated": "3", "exempt": "4", "non_billable": "0"}
TAX_KINDS = {indicator: treatment for treatment, indicator in BILLING_INDICATORS.items()}
# DGII Tabla IV (unidades de medida): code, Invoice API unit, and English label. The codes are the catalog the Timbro
# SDK accepts, in catalog order. A line without a code is a unit (43).
DGII_UNITS = (
    ("1", "barrel", "Barrel"),
    ("2", "bag", "Bag"),
    ("3", "jar", "Jar"),
    ("4", "bundle", "Bundle"),
    ("5", "bottle", "Bottle"),
    ("6", "box", "Box"),
    ("7", "cigarette_pack", "Cigarette pack"),
    ("8", "centimetre", "Centimetre"),
    ("9", "cylinder", "Cylinder"),
    ("10", "set", "Set"),
    ("11", "container", "Container"),
    ("12", "day", "Day"),
    ("13", "dozen", "Dozen"),
    ("14", "bale", "Bale"),
    ("15", "gallon", "Gallon"),
    ("16", "degree", "Degree"),
    ("17", "gram", "Gram"),
    ("18", "bulk", "Bulk"),
    ("19", "hour", "Hour"),
    ("20", "crate", "Crate"),
    ("21", "kilogram", "Kilogram"),
    ("22", "kilowatt_hour", "Kilowatt hour"),
    ("23", "pound", "Pound"),
    ("24", "litre", "Litre"),
    ("25", "lot", "Lot"),
    ("26", "metre", "Metre"),
    ("27", "square_metre", "Square metre"),
    ("28", "cubic_metre", "Cubic metre"),
    ("29", "million_btu", "Million BTU"),
    ("30", "minute", "Minute"),
    ("31", "package", "Package"),
    ("32", "pair", "Pair"),
    ("33", "foot", "Foot"),
    ("34", "piece", "Piece"),
    ("35", "roll", "Roll"),
    ("36", "envelope", "Envelope"),
    ("37", "second", "Second"),
    ("38", "tank", "Tank"),
    ("39", "ton", "Ton"),
    ("40", "tube", "Tube"),
    ("41", "yard", "Yard"),
    ("42", "square_yard", "Square yard"),
    ("43", "unit", "Unit"),
    ("44", "element", "Element"),
    ("45", "thousand", "Thousand"),
    ("46", "sack", "Sack"),
    ("47", "tin", "Tin"),
    ("48", "display", "Display"),
    ("49", "drum", "Drum"),
    ("50", "ration", "Ration"),
    ("51", "quintal", "Quintal"),
    ("52", "gross_register_tonnage", "Gross register tonnage"),
    ("53", "square_foot", "Square foot"),
    ("54", "passenger", "Passenger"),
    ("55", "inch", "Inch"),
    ("56", "boat_berth_stay", "Boat berth stay"),
    ("57", "tray", "Tray"),
    ("58", "hectare", "Hectare"),
    ("59", "millilitre", "Millilitre"),
    ("60", "milligram", "Milligram"),
    ("61", "ounce", "Ounce"),
    ("62", "troy_ounce", "Troy ounce"),
)
UNITS = {code: name for code, name, _label in DGII_UNITS}
# DGII FormaPago codes, and their names in Odoo, to the Invoice API payment method.
PAYMENT_METHODS = {
    "1": "cash",
    "2": "bank_transfer",
    "3": "card",
    "4": "credit_sale",
    "5": "gift_certificate",
    "6": "barter",
    "7": "credit_note",
    "8": "other",
}
# DGII additional tax codes and their rates.
ADDITIONAL_TAX_RATES = {
    "001": Decimal("0.10"),
    "002": Decimal("0.02"),
    "003": Decimal("0.16"),
    "004": Decimal("0.10"),
    "005": Decimal("0.17"),
}
ADDITIONAL_TAX_CODES = frozenset(ADDITIONAL_TAX_RATES)
# Closed lists of the Odoo fields and the request, as (key, English label).
try:
    from odoo.addons.l10n_do_fiscal.models.res_partner import (
        GOVERNMENT_ENTITY_KINDS as _FISCAL_GOVERNMENT_ENTITY_KINDS,
    )
    from odoo.addons.l10n_do_fiscal.models.res_partner import (
        SPECIAL_REGIME_BASIS_KINDS as _FISCAL_SPECIAL_REGIME_BASIS_KINDS,
    )

    GOVERNMENT_ENTITY_KINDS = tuple(_FISCAL_GOVERNMENT_ENTITY_KINDS)
    SPECIAL_REGIME_BASIS_KINDS = tuple(_FISCAL_SPECIAL_REGIME_BASIS_KINDS)
except ImportError:
    GOVERNMENT_ENTITY_KINDS = (
        ("central_government", "Central government"),
        ("decentralized_or_autonomous", "Decentralized or autonomous"),
        ("social_security", "Social security"),
        ("other_noncommercial_government", "Other noncommercial government entity"),
    )
    SPECIAL_REGIME_BASIS_KINDS = (
        ("special_law", "Special law"),
        ("ratified_contract", "Ratified contract"),
        ("ratified_agreement", "Ratified agreement"),
    )
EXPORTER_KINDS = (
    ("national_exporter", "National exporter"),
    ("free_zone_business", "Free zone company"),
)
ADJUSTMENT_CORRECTIONS = (
    ("cancel", "Cancel"),
    ("correct_text", "Correct Text"),
    ("correct_amounts", "Correct Amounts"),
)


def decimal_text(value, places: int, field: str, *, absolute: bool = False) -> str:
    try:
        number = Decimal(str(value if value is not None else "0"))
    except (InvalidOperation, ValueError) as exc:
        raise MappingError(
            "invalid_decimal",
            _lt("“%(field)s” is not a number"),
            _lt("Correct “%(field)s” before confirming."),
            field=field,
        ) from exc
    if absolute:
        number = abs(number)
    if number < 0:
        raise MappingError(
            "negative_decimal",
            _lt("“%(field)s” cannot be negative"),
            _lt("Correct “%(field)s” and try again."),
            field=field,
        )
    if number.as_tuple().exponent < -places:
        raise MappingError(
            "decimal_precision",
            _lt("“%(field)s” has more than %(places)s decimals"),
            _lt("Round “%(field)s” and try again."),
            field=field,
            places=places,
        )
    return format(number.quantize(Decimal(1).scaleb(-places)), "f")


def positive_decimal_text(value, places: int, field: str) -> str:
    result = decimal_text(value, places, field)
    if Decimal(result) <= 0:
        raise MappingError(
            "non_positive_decimal",
            _lt("“%(field)s” must be greater than zero"),
            _lt("Correct “%(field)s” and try again."),
            field=field,
        )
    return result


def text(value, field: str, maximum: int) -> str:
    result = str(value or "")
    if not result.strip() or len(result) > maximum:
        raise MappingError(
            "text_invalid",
            _lt("“%(field)s” cannot be empty or longer than %(maximum)s characters"),
            _lt("Correct “%(field)s” and try again."),
            field=field,
            maximum=maximum,
        )
    return result


def item_name(value) -> str:
    """The first line of a label, cut at a word to fit the DGII's 80-character item name."""
    return _cut_at_word(next(iter(str(value or "").strip().splitlines()), "").strip(), 80)


def additional_description(value, name: str) -> str | None:
    """A line's own text for the e-CF's DescripcionItem, or None when it says nothing beyond the item name.

    Characters XML 1.0 forbids are dropped, and text past the DGII's 1,000 characters is cut at a word.
    """
    description = "".join(character for character in str(value or "") if _xml_10_character(character)).strip()
    if not description or description == name:
        return None
    return _cut_at_word(description, 1000)


def _cut_at_word(value: str, maximum: int) -> str:
    if len(value) <= maximum:
        return value
    cut = value[: maximum - 1].rsplit(" ", 1)[0].rstrip(" ,;:-\t\r\n")
    return f"{cut}…"


def contact_details(party: dict) -> dict:
    """The optional email and address of an e-CF party; one that does not fit the DGII's limits is left out."""
    details = {}
    email = re.split(r"[;,\s]+", str(party.get("email") or "").strip())[0]
    if email and len(email) <= 80:
        details["email"] = email
    address = str(party.get("address") or "").strip()
    if address and len(address) <= 100:
        details["address"] = address
    return details


def iso_date(value, field: str) -> str:
    """Validate a date and return the ISO form the Invoice API uses."""
    if not value:
        raise MappingError(
            "missing_date", _lt("“%(field)s” is missing"), _lt("Enter “%(field)s” and try again."), field=field
        )
    result = value.isoformat() if hasattr(value, "isoformat") else str(value)
    try:
        parsed = datetime.strptime(result, "%Y-%m-%d").date()
    except (TypeError, ValueError) as exc:
        raise MappingError(
            "invalid_date",
            _lt("“%(field)s” is not a valid date"),
            _lt("Correct “%(field)s” and try again."),
            field=field,
        ) from exc
    if parsed.isoformat() != result or not 1900 <= parsed.year <= 2099:
        raise MappingError(
            "invalid_date",
            _lt("“%(field)s” is not a valid date"),
            _lt("Correct “%(field)s” and try again."),
            field=field,
        )
    return result


def document_type(snapshot: dict) -> str:
    code = str(snapshot.get("document_type") or "32")
    if code not in SUPPORTED_DOCUMENT_TYPES:
        raise MappingError(
            "document_type_unknown",
            _lt("Timbro does not issue type E%(document_type)s"),
            _lt("Choose a document type between E31 and E47."),
            document_type=code,
        )
    return code


def tax_id(value, field: str) -> str:
    normalized = re.sub(r"[- ]", "", str(value or ""))
    if not re.fullmatch(r"[0-9]{9}(?:[0-9]{2})?", normalized):
        raise MappingError(
            "tax_id_invalid",
            _lt("“%(field)s” is not an RNC or a cédula"),
            _lt("Correct “%(field)s” and try again."),
            field=field,
        )
    return normalized


def normalize_isr_type_code(raw) -> str:
    """Return a two-digit zero-padded DGII ISR withholding type code, or empty string."""
    code = str(raw or "").strip()
    return code.zfill(2) if code.isdigit() else code


def location_code(value, field: str) -> str | None:
    code = str(value or "")
    if not code:
        return None
    if not re.fullmatch(r"[0-9]{6}", code):
        raise MappingError(
            "supplier_location_code_invalid",
            _lt("The DGII code of the supplier's “%(field)s” must have six digits"),
            _lt("Copy the six-digit code from the DGII Table III of provinces and municipalities."),
            field=field,
        )
    return code


def money(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def snapshot_money(value) -> Decimal:
    """Read an Odoo float amount at cent precision, discarding binary float noise."""
    return money(abs(Decimal(str(value or 0))))


def exchange(snapshot: dict) -> tuple[Decimal, str]:
    """Return the rate to DOP and the pricing currency for an Invoice request."""
    code = str(snapshot.get("currency") or "DOP").upper()
    if code == "DOP":
        return Decimal("1"), code
    if code not in FOREIGN_CURRENCIES:
        raise MappingError(
            "currency_unsupported",
            _lt("The DGII does not accept the currency %(currency)s"),
            _lt("Use Dominican pesos or another currency that the DGII accepts."),
            currency=code,
        )
    rate = positive_decimal_text(snapshot.get("exchange_rate"), 4, _lt("exchange rate"))
    if Decimal(rate) >= Decimal("1000"):
        raise MappingError(
            "exchange_rate_invalid",
            _lt("The exchange rate cannot have more than three digits before the decimal point"),
            _lt("Enter a positive exchange rate with at most three digits before the decimal point."),
        )
    return Decimal(rate), code


def require_dop(snapshot: dict, documents: str = _lt("invoices")) -> None:
    if snapshot.get("currency", "DOP") != "DOP":
        raise MappingError(
            "invoice_currency_unsupported",
            _lt("For now, Timbro issues %(documents)s only in Dominican pesos"),
            _lt("Use Dominican pesos until Timbro supports %(documents)s in another currency."),
            documents=documents,
        )


def _xml_10_character(character: str) -> bool:
    code = ord(character)
    return (
        code in (0x09, 0x0A, 0x0D) or 0x20 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD or 0x10000 <= code <= 0x10FFFF
    )


def _xml_10_text(value: str) -> bool:
    return all(_xml_10_character(character) for character in value)


def _internal_code(value) -> str | None:
    """The product reference an e-CF item carries as its internal code; None when the line has none."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 35 or not _xml_10_text(value):
        raise MappingError(
            "internal_code_invalid",
            _lt("The product reference cannot be used in an e-CF item code"),
            _lt(
                "Use a nonblank reference of up to 35 characters containing only XML 1.0 characters "
                "before issuing the invoice."
            ),
        )
    return value


def fiscal_line(entry: dict, *, document_type: str) -> dict:
    """Validate one snapshot line and return the facts the fiscal totals and the request items share.

    Credit and debit notes carry the absolute unit price of the lines they adjust.
    """
    identifier = text(entry.get("source_line_id"), _lt("line reference"), 128)
    treatment = str(entry.get("tax_treatment") or "")
    if treatment not in BILLING_INDICATORS:
        raise MappingError(
            "tax_treatment_missing",
            _lt("A tax on line %(identifier)s has no e-CF invoicing indicator"),
            _lt("Open it in Invoicing › Configuration › Taxes, choose its e-CF invoicing indicator, and try again."),
            identifier=identifier,
        )
    kind = str(entry.get("item_kind") or "good")
    if kind not in {"good", "service"}:
        raise MappingError(
            "item_kind_invalid",
            _lt("Line %(identifier)s does not say whether it is a good or a service"),
            _lt("Check the product type and try again."),
            identifier=identifier,
        )
    unit_code = str(entry.get("measurement_unit") or "43")
    unit = UNITS.get(unit_code)
    if unit is None:
        raise MappingError(
            "invoice_unit_unsupported",
            _lt("The unit of measure “%(unit_code)s” is not in the DGII catalog"),
            _lt("Choose a DGII unit from the catalog on the unit of measure and try again."),
            unit_code=unit_code,
        )
    billing_indicator = BILLING_INDICATORS[treatment]
    if document_type == "41" and billing_indicator == "0":
        raise MappingError(
            "purchase_line_non_billable",
            _lt("The Comprobante de Compras (E41) does not allow non-billable lines"),
            _lt("Use a billable or exempt line and try again."),
        )
    name = text(item_name(entry.get("description")), _lt("line description"), 80)
    unit_price = entry.get("unit_price")
    discount = Decimal(str(entry.get("discount") or 0))
    if discount and document_type not in LINE_ADJUSTMENT_DOCUMENT_TYPES:
        unit_price = _discounted_unit_price(entry, discount)
        discount = Decimal("0")
    result = {
        "source_line_id": identifier,
        "name": name,
        "additional_description": additional_description(entry.get("additional_description"), name),
        "quantity": positive_decimal_text(
            entry.get("quantity"), 2, _lt("quantity of line %(identifier)s", identifier=identifier)
        ),
        "unit": unit,
        "kind": kind,
        "unit_price": decimal_text(
            unit_price,
            4,
            _lt("price of line %(identifier)s", identifier=identifier),
            absolute=document_type in {"33", "34"},
        ),
        "billing_indicator": billing_indicator,
        "tax_included": bool(entry.get("tax_included")) and treatment in {"itbis_18", "itbis_16"},
        "internal_code": _internal_code(entry.get("internal_code")),
    }
    if discount:
        decimal_text(abs(discount), 2, _lt("discount of line %(identifier)s", identifier=identifier))
        result["discount"] = format(discount.normalize(), "f")
    additional = list(entry.get("additional_tax_codes") or [])
    if additional:
        if document_type in {"43", "46", "47"}:
            raise MappingError(
                "additional_tax_unsupported",
                _lt("Type E%(document_type)s does not allow additional taxes"),
                _lt("Remove the additional tax from the line and try again."),
                document_type=document_type,
            )
        if not ADDITIONAL_TAX_CODES.issuperset(map(str, additional)):
            raise MappingError(
                "additional_tax_invalid",
                _lt("The DGII does not accept that additional tax"),
                _lt("Use the legal tip or remove the tax and try again."),
            )
        result["additional_tax_codes"] = [str(code) for code in additional]
    return result


def _discounted_unit_price(entry: dict, discount: Decimal) -> Decimal:
    """The unit price with its percent discount, for a type that has no line discount.

    Timbro multiplies quantity by the unit price without rounding, and the DGII allows four decimals per unit.
    """
    exact = Decimal(str(entry.get("unit_price") or 0)) * (1 - discount / 100)
    quantized = exact.quantize(Decimal("0.0001"))
    if exact != quantized:
        raise MappingError(
            "unit_price_precision_unsupported",
            _lt("The price of “%(description)s” with its discount (%(price)s) needs more than four decimals per unit"),
            _lt("The DGII allows four decimals per unit. Adjust the line's price or discount and try again."),
            description=entry.get("description"),
            price=format(exact.normalize(), "f"),
        )
    return quantized


def fiscal_lines(snapshot: dict, document_type: str) -> list[dict]:
    result = [fiscal_line(entry, document_type=document_type) for entry in snapshot.get("lines", [])]
    if not result:
        raise MappingError(
            "empty_invoice",
            _lt("The document E%(document_type)s needs at least one line"),
            _lt("Add a line and try again."),
            document_type=document_type,
        )
    return result


def payment_allocations(snapshot: dict) -> list[dict]:
    """Group the snapshot's payments by DGII FormaPago, in code order, as at most seven amounts."""
    allocations = snapshot.get("payment_allocations") or []
    if not isinstance(allocations, list):
        raise MappingError(
            "payment_allocations_invalid",
            _lt("The payment methods are not valid"),
            _lt("Check the invoice payments and try again."),
        )
    grouped: dict[str, Decimal] = {}
    for allocation in allocations:
        method = str(allocation.get("method") or "")
        if method not in PAYMENT_METHODS:
            raise MappingError(
                "payment_method_invalid",
                _lt("A payment method has no DGII code (1 to 8)"),
                _lt("Choose the DGII payment form on the payment method and try again."),
            )
        amount = decimal_text(allocation.get("amount"), 2, _lt("payment amount"))
        if Decimal(amount) <= 0:
            raise MappingError(
                "payment_allocation_invalid",
                _lt("Each payment must be greater than zero"),
                _lt("Correct the payment and try again."),
            )
        grouped[method] = grouped.get(method, Decimal("0")) + Decimal(amount)
    if len(grouped) > 7:
        raise MappingError(
            "payment_allocations_invalid",
            _lt("The DGII allows up to seven payment forms per invoice"),
            _lt("Combine the payments into fewer payment forms and try again."),
        )
    return [{"method": method, "amount": money(amount)} for method, amount in sorted(grouped.items())]


def payment_type(snapshot: dict, *, optional: bool = False) -> str | None:
    """Return the DGII TipoPago: cash (1), credit (2), or free (3); only a credit sale has a due date."""
    value = snapshot.get("payment_type")
    if value in (None, False, ""):
        if not optional:
            value = "1"
        elif snapshot.get("payment_due"):
            raise MappingError(
                "payment_due_unexpected",
                _lt("Only a credit payment has a due date"),
                _lt("Use a credit payment term or remove the date."),
            )
        else:
            return None
    value = str(value)
    if value not in {"1", "2", "3"}:
        raise MappingError(
            "payment_type_invalid",
            _lt("The payment type must be cash (1), credit (2), or free (3)"),
            _lt("Correct the payment term and try again."),
        )
    if value == "2" and not snapshot.get("payment_due"):
        raise MappingError(
            "payment_due_missing",
            _lt("A credit sale needs a due date"),
            _lt("Enter the due date and try again."),
        )
    if value != "2" and snapshot.get("payment_due"):
        raise MappingError(
            "payment_due_unexpected",
            _lt("Only a credit sale has a due date"),
            _lt("Use a credit payment term or remove the date."),
        )
    return value

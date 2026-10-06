# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Validate the values of an Odoo snapshot and normalize them for the Invoice API."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .errors import MappingError

SUPPORTED_DOCUMENT_TYPES = frozenset({"31", "32", "33", "34", "41", "43", "44", "45", "46", "47"})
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
# DGII unit codes (Tabla de Unidades de Medida) and their names, to the Invoice API unit.
UNITS = {
    "43": "unit",
    "21": "kilogram",
    "24": "litre",
    "26": "metre",
    "34": "piece",
    "unit": "unit",
    "kilogram": "kilogram",
    "litre": "litre",
    "metre": "metre",
    "piece": "piece",
}
# DGII FormaPago codes, and their names in Odoo, to the Invoice API payment method.
PAYMENT_METHODS = {
    "1": "cash",
    "2": "bankTransfer",
    "3": "card",
    "4": "creditSale",
    "5": "giftCertificate",
    "6": "barter",
    "7": "creditNote",
    "8": "other",
}
PAYMENT_METHOD_CODES = {
    **{code: code for code in PAYMENT_METHODS},
    "cash": "1",
    "bank_transfer": "2",
    "transfer": "2",
    "cheque": "2",
    "check": "2",
    "deposit": "2",
    "card": "3",
    "credit_sale": "4",
    "credit": "4",
    "gift_certificate": "5",
    "barter": "6",
    "credit_note": "7",
    "other": "8",
}
ADDITIONAL_TAX_CODES = frozenset({"001", "002", "003", "004", "005"})


def decimal_text(value, places: int, field: str, *, absolute: bool = False) -> str:
    try:
        number = Decimal(str(value if value is not None else "0"))
    except (InvalidOperation, ValueError) as exc:
        raise MappingError(
            "invalid_decimal", f"«{field}» no es un número", f"Corrige «{field}» antes de confirmar."
        ) from exc
    if absolute:
        number = abs(number)
    if number < 0:
        raise MappingError(
            "negative_decimal", f"«{field}» no puede ser negativo", f"Corrige «{field}» e inténtalo otra vez."
        )
    if number.as_tuple().exponent < -places:
        raise MappingError(
            "decimal_precision",
            f"«{field}» tiene más de {places} decimales",
            f"Redondea «{field}» e inténtalo otra vez.",
        )
    return format(number.quantize(Decimal(1).scaleb(-places)), "f")


def positive_decimal_text(value, places: int, field: str) -> str:
    result = decimal_text(value, places, field)
    if Decimal(result) <= 0:
        raise MappingError(
            "non_positive_decimal", f"«{field}» debe ser mayor que cero", f"Corrige «{field}» e inténtalo otra vez."
        )
    return result


def text(value, field: str, maximum: int) -> str:
    result = str(value or "")
    if not result.strip() or len(result) > maximum:
        raise MappingError(
            "text_invalid",
            f"«{field}» no puede estar vacío ni pasar de {maximum} caracteres",
            f"Corrige «{field}» e inténtalo otra vez.",
        )
    return result


def iso_date(value, field: str) -> str:
    """Validate a date and return the ISO form the Invoice API uses."""
    if not value:
        raise MappingError("missing_date", f"Falta «{field}»", f"Escribe «{field}» e inténtalo otra vez.")
    result = value.isoformat() if hasattr(value, "isoformat") else str(value)
    try:
        parsed = datetime.strptime(result, "%Y-%m-%d").date()
    except (TypeError, ValueError) as exc:
        raise MappingError(
            "invalid_date", f"«{field}» no es una fecha válida", f"Corrige «{field}» e inténtalo otra vez."
        ) from exc
    if parsed.isoformat() != result or not 1900 <= parsed.year <= 2099:
        raise MappingError(
            "invalid_date", f"«{field}» no es una fecha válida", f"Corrige «{field}» e inténtalo otra vez."
        )
    return result


def document_type(snapshot: dict) -> str:
    code = str(snapshot.get("document_type") or "32")
    if code not in SUPPORTED_DOCUMENT_TYPES:
        raise MappingError(
            "document_type_unknown",
            f"Timbro no emite el tipo E{code}",
            "Elige un tipo de comprobante entre E31 y E47.",
        )
    return code


def tax_id(value, field: str) -> str:
    normalized = re.sub(r"[- ]", "", str(value or ""))
    if not re.fullmatch(r"[0-9]{9}(?:[0-9]{2})?", normalized):
        raise MappingError(
            "tax_id_invalid", f"«{field}» no es un RNC ni una cédula", f"Corrige «{field}» e inténtalo otra vez."
        )
    return normalized


def location_code(value, field: str) -> str | None:
    code = str(value or "")
    if not code:
        return None
    if not re.fullmatch(r"[0-9]{6}", code):
        raise MappingError(
            "supplier_location_code_invalid",
            f"El código DGII de «{field}» del proveedor debe tener seis dígitos",
            "Copia el código de seis dígitos de la Tabla III de provincias y municipios de la DGII.",
        )
    return code


def money(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def snapshot_money(value) -> Decimal:
    """Read an Odoo float amount at cent precision, discarding binary float noise."""
    return money(abs(Decimal(str(value or 0))))


def exchange(snapshot: dict) -> tuple[Decimal, dict | None]:
    """Return the rate to DOP and the Invoice API foreign-currency block, or `None` for DOP."""
    code = str(snapshot.get("currency") or "DOP").upper()
    if code == "DOP":
        return Decimal("1"), None
    if code not in FOREIGN_CURRENCIES:
        raise MappingError(
            "currency_unsupported",
            f"La DGII no admite la moneda {code}",
            "Usa pesos dominicanos u otra moneda que admita la DGII.",
        )
    rate = positive_decimal_text(snapshot.get("exchange_rate"), 4, "tasa de cambio")
    return Decimal(rate), {"currencyCode": code, "exchangeRate": rate}


def require_dop(snapshot: dict, documents: str = "facturas") -> None:
    if snapshot.get("currency", "DOP") != "DOP":
        raise MappingError(
            "invoice_currency_unsupported",
            f"La emisión canónica de {documents} solo admite pesos dominicanos",
            f"Usa pesos dominicanos hasta que Timbro admita {documents} en otra moneda.",
        )


def _xml_10_text(value: str) -> bool:
    return all(
        ord(character) in (0x09, 0x0A, 0x0D)
        or 0x20 <= ord(character) <= 0xD7FF
        or 0xE000 <= ord(character) <= 0xFFFD
        or 0x10000 <= ord(character) <= 0x10FFFF
        for character in value
    )


def _item_codes(value) -> list[dict[str, str]]:
    error = MappingError(
        "item_codes_invalid",
        "The e-CF item-code list is invalid.",
        "Use up to five codes per line, with type codes up to 14 characters and values up to 35.",
    )
    if not isinstance(value, list) or len(value) > 5:
        raise error
    for item_code in value:
        if (
            not isinstance(item_code, dict)
            or set(item_code) != {"type_code", "code"}
            or not all(
                isinstance(part, str) and part.strip() and len(part) <= maximum and _xml_10_text(part)
                for part, maximum in ((item_code["type_code"], 14), (item_code["code"], 35))
            )
        ):
            raise error
    return [{"typeCode": item_code["type_code"], "code": item_code["code"]} for item_code in value]


def fiscal_line(entry: dict, *, document_type: str) -> dict:
    """Validate one snapshot line and return the facts the fiscal totals and the request items share.

    Credit and debit notes carry the absolute unit price of the lines they adjust.
    """
    identifier = text(entry.get("source_line_id"), "referencia de la línea", 128)
    treatment = str(entry.get("tax_treatment") or "")
    if treatment not in BILLING_INDICATORS:
        raise MappingError(
            "tax_treatment_missing",
            f"Un impuesto de la línea {identifier} no tiene tratamiento para la DGII",
            "Ábrelo en Facturación › Configuración › Impuestos, elige su tratamiento e inténtalo otra vez.",
        )
    kind = str(entry.get("item_kind") or "good")
    if kind not in {"good", "service"}:
        raise MappingError(
            "item_kind_invalid",
            f"La línea {identifier} no dice si es un bien o un servicio",
            "Revisa el tipo del producto e inténtalo otra vez.",
        )
    unit_code = str(entry.get("measurement_unit") or "43")
    unit = UNITS.get(unit_code)
    if unit is None:
        raise MappingError(
            "invoice_unit_unsupported",
            f"La unidad de medida «{unit_code}» todavía no se puede emitir como factura",
            "Configura una unidad equivalente a unidad, kilogramo, litro, metro o pieza.",
        )
    billing_indicator = BILLING_INDICATORS[treatment]
    if document_type == "41" and billing_indicator == "0":
        raise MappingError(
            "purchase_line_non_billable",
            "El Comprobante de Compras (E41) no admite líneas no facturables",
            "Usa una línea facturable o exenta e inténtalo otra vez.",
        )
    result = {
        "source_line_id": identifier,
        "name": text(entry.get("description"), "descripción de la línea", 80),
        "quantity": positive_decimal_text(entry.get("quantity"), 2, f"cantidad de la línea {identifier}"),
        "unit": unit,
        "kind": kind,
        "unit_price": decimal_text(
            entry.get("unit_price"),
            4,
            f"precio de la línea {identifier}",
            absolute=document_type in {"33", "34"},
        ),
        "billing_indicator": billing_indicator,
        "tax_included": bool(entry.get("tax_included")) and treatment in {"itbis_18", "itbis_16"},
        "item_codes": _item_codes(entry.get("item_codes", [])),
    }
    additional = list(entry.get("additional_tax_codes") or [])
    if entry.get("additional_tax"):
        additional.append(entry["additional_tax"])
    if additional:
        if document_type in {"43", "46", "47"}:
            raise MappingError(
                "additional_tax_unsupported",
                f"El tipo E{document_type} no admite impuestos adicionales",
                "Quita el impuesto adicional de la línea e inténtalo otra vez.",
            )
        codes = []
        for code in additional:
            code = str(code.get("kind") or code.get("code")) if isinstance(code, dict) else str(code)
            code = "001" if code == "legal_tip" else code
            if code not in ADDITIONAL_TAX_CODES:
                raise MappingError(
                    "additional_tax_invalid",
                    "La DGII no admite ese impuesto adicional",
                    "Usa la propina legal o quita el impuesto e inténtalo otra vez.",
                )
            codes.append(code)
        result["additional_tax_codes"] = codes
    return result


def fiscal_lines(snapshot: dict, document_type: str) -> list[dict]:
    result = [fiscal_line(entry, document_type=document_type) for entry in snapshot.get("lines", [])]
    if not result:
        raise MappingError(
            "empty_invoice",
            f"El comprobante E{document_type} necesita al menos una línea",
            "Añade una línea e inténtalo otra vez.",
        )
    return result


def payment_allocations(snapshot: dict) -> list[dict]:
    """Group the snapshot's payments by DGII FormaPago, in code order, as at most seven amounts."""
    allocations = snapshot.get("payment_allocations") or []
    if not isinstance(allocations, list):
        raise MappingError(
            "payment_allocations_invalid",
            "Las formas de pago no son válidas",
            "Revisa los pagos de la factura e inténtalo otra vez.",
        )
    grouped: dict[str, Decimal] = {}
    for allocation in allocations:
        method = PAYMENT_METHOD_CODES.get(str(allocation.get("method") or "").lower())
        if method is None:
            raise MappingError(
                "payment_method_invalid",
                "Una forma de pago no tiene código de la DGII (del 1 al 8)",
                "Elige la forma de pago para la DGII del método de pago e inténtalo otra vez.",
            )
        amount = decimal_text(allocation.get("amount"), 2, "monto del pago")
        if Decimal(amount) <= 0:
            raise MappingError(
                "payment_allocation_invalid",
                "Cada pago debe ser mayor que cero",
                "Corrige el pago e inténtalo otra vez.",
            )
        grouped[method] = grouped.get(method, Decimal("0")) + Decimal(amount)
    if len(grouped) > 7:
        raise MappingError(
            "payment_allocations_invalid",
            "La DGII admite hasta siete formas de pago por factura",
            "Junta los pagos en menos formas de pago e inténtalo otra vez.",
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
                "Solo un pago a crédito lleva fecha de vencimiento",
                "Usa un plazo de pago a crédito o quita la fecha.",
            )
        else:
            return None
    value = str(value)
    if value not in {"1", "2", "3"}:
        raise MappingError(
            "payment_type_invalid",
            "El tipo de pago debe ser contado (1), crédito (2) o gratuito (3)",
            "Corrige el plazo de pago e inténtalo otra vez.",
        )
    if value == "2" and not snapshot.get("payment_due"):
        raise MappingError(
            "payment_due_missing",
            "Una venta a crédito necesita fecha de vencimiento",
            "Escribe la fecha de vencimiento e inténtalo otra vez.",
        )
    if value != "2" and snapshot.get("payment_due"):
        raise MappingError(
            "payment_due_unexpected",
            "Solo una venta a crédito lleva fecha de vencimiento",
            "Usa un plazo de pago a crédito o quita la fecha.",
        )
    return value

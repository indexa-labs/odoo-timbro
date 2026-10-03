# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Pure Odoo-to-Timbro Source mapping for the all-ten contract.

Odoo owns commercial calculation. This module projects those values into the
Source fiscal-operation wire vocabulary; Timbro owns fiscal canonicalization.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


class MappingError(ValueError):
    """A move cannot be represented by the reviewed Source contract."""

    def __init__(self, code: str, message: str, action: str):
        super().__init__(message)
        self.code = code
        self.action = action


def reconcile_source_net_unit_price(total_excluded, quantity, currency_rounding) -> Decimal:
    """Quantize a net unit price to Source precision without changing its line total."""
    total = Decimal(str(total_excluded))
    quantity = Decimal(str(quantity))
    currency_quantum = Decimal(str(currency_rounding))
    unit_price = (total / quantity).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    def round_to_quantum(amount: Decimal, quantum: Decimal) -> Decimal:
        return (amount / quantum).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * quantum

    reconstructed_total = unit_price * quantity
    if round_to_quantum(reconstructed_total, currency_quantum) != round_to_quantum(
        total, currency_quantum
    ) or round_to_quantum(reconstructed_total, Decimal("0.01")) != round_to_quantum(total, Decimal("0.01")):
        raise MappingError(
            "net_unit_price_unrepresentable",
            "La base neta no se puede representar con cuatro decimales por unidad sin alterar el total",
            "Usa una cantidad y un precio que concilien al redondear el precio unitario a cuatro decimales",
        )
    return unit_price


SUPPORTED_DOCUMENT_TYPES = frozenset(str(code) for code in (31, 32, 33, 34, 41, 43, 44, 45, 46, 47))
TAX_TREATMENTS = {"itbis_18", "itbis_16", "zero_rated", "exempt", "non_billable"}
FOREIGN_CURRENCIES = {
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
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
EXPIRY_REQUIRED_DOCUMENT_TYPES = {"31", "33", "41", "44", "45", "46", "47"}
EXPIRY_FORBIDDEN_DOCUMENT_TYPES = {"32", "34", "43"}
PAYMENT_METHODS = {
    "1": "1",
    "cash": "1",
    "2": "2",
    "bank_transfer": "2",
    "transfer": "2",
    "cheque": "2",
    "check": "2",
    "deposit": "2",
    "3": "3",
    "card": "3",
    "4": "4",
    "credit_sale": "4",
    "credit": "4",
    "5": "5",
    "gift_certificate": "5",
    "6": "6",
    "barter": "6",
    "7": "7",
    "credit_note": "7",
    "8": "8",
    "other": "8",
}
MEASUREMENT_UNITS = {
    "unit": "31",
    "piece": "31",
    "kilogram": "8",
    "litre": "9",
    "liter": "9",
    "metre": "10",
    "31": "31",
    "43": "43",
    "un": "31",
    "u": "31",
    "kg": "8",
    "l": "9",
    "m": "10",
}
INVOICE_UNITS = {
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
INVOICE_PAYMENT_METHODS = {
    "1": "cash",
    "2": "bankTransfer",
    "3": "card",
    "4": "creditSale",
    "5": "giftCertificate",
    "6": "barter",
    "7": "creditNote",
    "8": "other",
}
GOVERNMENT_KINDS = {
    "central_government",
    "decentralized_or_autonomous",
    "social_security",
    "other_noncommercial_government",
}
BUYER_FIELD_LABELS = {
    "contact_name": "contacto del cliente",
    "email": "correo del cliente",
    "address": "dirección del cliente",
    "municipality_code": "municipio del cliente",
    "province_code": "provincia del cliente",
    "purchase_order_number": "orden de compra del cliente",
    "internal_code": "código interno del cliente",
}
SPECIAL_REGIME_BASIS_KINDS = {"special_law", "ratified_contract", "ratified_agreement"}
ITBIS_RATES = {"1": Decimal("0.18"), "2": Decimal("0.16")}
TAX_INCLUSIVE_DOCUMENT_TYPES = {"31", "32", "33", "34", "45"}
FISCAL_TOTALS_ERROR_CODES = {"fiscal_totals_mismatch", "payment_allocation_total_mismatch"}
ADDITIONAL_TAX_RATES = {
    "001": Decimal("0.10"),
    "002": Decimal("0.02"),
    "003": Decimal("0.16"),
    "004": Decimal("0.10"),
    "005": Decimal("0.17"),
}


def _decimal(value, places: int, field: str, *, absolute: bool = False) -> str:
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
    quantum = Decimal(1).scaleb(-places)
    if number.as_tuple().exponent < -places:
        raise MappingError(
            "decimal_precision",
            f"«{field}» tiene más de {places} decimales",
            f"Redondea «{field}» e inténtalo otra vez.",
        )
    return format(number.quantize(quantum), "f")


def _positive_decimal(value, places: int, field: str) -> str:
    result = _decimal(value, places, field)
    if Decimal(result) <= 0:
        raise MappingError(
            "non_positive_decimal", f"«{field}» debe ser mayor que cero", f"Corrige «{field}» e inténtalo otra vez."
        )
    return result


def _text(value, field: str, maximum: int, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    result = str(value or "")
    if not result.strip() or len(result) > maximum:
        raise MappingError(
            "text_invalid",
            f"«{field}» no puede estar vacío ni pasar de {maximum} caracteres",
            f"Corrige «{field}» e inténtalo otra vez.",
        )
    return result


def _date(value, field: str) -> str:
    if not value:
        raise MappingError("missing_date", f"Falta «{field}»", f"Escribe «{field}» e inténtalo otra vez.")
    result = value.strftime("%d-%m-%Y") if hasattr(value, "strftime") else str(value)
    try:
        datetime.strptime(result, "%d-%m-%Y")
    except (TypeError, ValueError) as exc:
        raise MappingError(
            "invalid_date", f"«{field}» no es una fecha válida", f"Corrige «{field}» e inténtalo otra vez."
        ) from exc
    return result


def _invoice_date(value, field: str) -> str:
    """Validate an API invoice date and retain its public ISO representation."""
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


def _document_type(snapshot: dict) -> str:
    document_type = str(snapshot.get("document_type") or "32")
    if document_type not in SUPPORTED_DOCUMENT_TYPES:
        raise MappingError(
            "document_type_unknown",
            f"Timbro no emite el tipo E{document_type}",
            "Elige un tipo de comprobante entre E31 y E47.",
        )
    return document_type


def _tax_id(value, field: str) -> str:
    normalized = re.sub(r"[- ]", "", str(value or ""))
    if not re.fullmatch(r"[0-9]{9}(?:[0-9]{2})?", normalized):
        raise MappingError(
            "tax_id_invalid", f"«{field}» no es un RNC ni una cédula", f"Corrige «{field}» e inténtalo otra vez."
        )
    return normalized


def _dgii_location_code(value, field: str) -> str | None:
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


def _buyer(snapshot: dict, *, required: bool = False) -> dict:
    buyer = snapshot.get("buyer") or {}
    kind = buyer.get("identity_kind")
    if kind == "anonymous":
        if required:
            raise MappingError(
                "buyer_required",
                "Este comprobante necesita un cliente identificado",
                "Elige un cliente con RNC, cédula o identificación extranjera e inténtalo otra vez.",
            )
        return {"identity_kind": "anonymous"}
    if kind is None and not required and not buyer.get("tax_id"):
        return {"identity_kind": "anonymous"}
    if kind == "foreign":
        return {
            "identity_kind": "foreign",
            "foreign_identifier": _text(buyer.get("foreign_identifier"), "identificación extranjera del cliente", 20),
            "legal_name": _text(buyer.get("legal_name"), "razón social del cliente", 150),
        }
    if kind not in {None, "domestic"}:
        raise MappingError(
            "buyer_identity_invalid",
            "El tipo de identidad del cliente no es válido",
            "Elige consumidor final, identidad dominicana o identidad extranjera.",
        )
    result = {
        "identity_kind": "domestic",
        "buyer": {
            "tax_id": _tax_id(buyer.get("tax_id"), "RNC o cédula del cliente"),
            "legal_name": _text(buyer.get("legal_name"), "razón social del cliente", 150),
        },
    }
    for key, maximum in (
        ("contact_name", 80),
        ("email", 80),
        ("address", 100),
        ("municipality_code", 6),
        ("province_code", 6),
        ("purchase_order_number", 20),
        ("internal_code", 20),
    ):
        value = buyer.get(key)
        if value not in (None, False) and str(value).strip():
            result["buyer"][key] = _text(value, BUYER_FIELD_LABELS[key], maximum)
    return result


def _simple_buyer(snapshot: dict, *, required: bool = False) -> dict:
    projected = _buyer(snapshot, required=required)
    return projected["buyer"] if projected.get("identity_kind") == "domestic" else projected


def _currency(snapshot: dict) -> tuple[str, dict | None]:
    code = str(snapshot.get("currency") or "DOP").upper()
    if code == "DOP":
        return "DOP", None
    if code not in FOREIGN_CURRENCIES:
        raise MappingError(
            "currency_unsupported",
            f"La DGII no admite la moneda {code}",
            "Usa pesos dominicanos u otra moneda que admita la DGII.",
        )
    rate = _positive_decimal(snapshot.get("exchange_rate"), 4, "tasa de cambio")
    return "DOP", {"currency_code": code, "exchange_rate": rate}


def _measurement_unit(value) -> str:
    unit = MEASUREMENT_UNITS.get(str(value or "").lower())
    if unit is None:
        raise MappingError(
            "measurement_unit_invalid",
            "La unidad de medida de la línea no tiene código de la DGII",
            "Elige en la unidad de medida su código de la DGII (del 1 al 62).",
        )
    return unit


def _item_codes(value) -> list[dict[str, str]]:
    error = MappingError(
        "item_codes_invalid",
        "The e-CF item-code list is invalid.",
        "Use up to five codes per line, with type codes up to 14 characters and values up to 35.",
    )
    if not isinstance(value, list) or len(value) > 5:
        raise error
    normalized = []
    for item_code in value:
        if not isinstance(item_code, dict) or set(item_code) != {"type_code", "code"}:
            raise error
        type_code = item_code["type_code"]
        code = item_code["code"]
        if (
            not isinstance(type_code, str)
            or not type_code.strip()
            or len(type_code) > 14
            or not _xml_10_text(type_code)
            or not isinstance(code, str)
            or not code.strip()
            or len(code) > 35
            or not _xml_10_text(code)
        ):
            raise error
        normalized.append({"type_code": type_code, "code": code})
    return normalized


def _xml_10_text(value: str) -> bool:
    return all(
        ord(character) in (0x09, 0x0A, 0x0D)
        or 0x20 <= ord(character) <= 0xD7FF
        or 0xE000 <= ord(character) <= 0xFFFD
        or 0x10000 <= ord(character) <= 0x10FFFF
        for character in value
    )


def _line(line: dict, *, document_type: str, adjustment: bool = False) -> dict:
    identifier = _text(line.get("source_line_id"), "referencia de la línea", 128)
    description = _text(line.get("description"), "descripción de la línea", 80)
    treatment = str(line.get("tax_treatment") or "")
    if treatment not in TAX_TREATMENTS:
        raise MappingError(
            "tax_treatment_missing",
            f"Un impuesto de la línea {identifier} no tiene tratamiento para la DGII",
            "Ábrelo en Facturación › Configuración › Impuestos, elige su tratamiento e inténtalo otra vez.",
        )
    item_kind = str(line.get("item_kind") or "good")
    if item_kind not in {"good", "service"}:
        raise MappingError(
            "item_kind_invalid",
            f"La línea {identifier} no dice si es un bien o un servicio",
            "Revisa el tipo del producto e inténtalo otra vez.",
        )
    result = {
        "source_line_id": identifier,
        "name": description,
        "quantity": _positive_decimal(line.get("quantity"), 2, f"cantidad de la línea {identifier}"),
        "measurement_unit": _measurement_unit(line.get("measurement_unit") or "unit"),
        "unit_price": _decimal(line.get("unit_price"), 4, f"precio de la línea {identifier}", absolute=adjustment),
        "billing_indicator": {"itbis_18": "1", "itbis_16": "2", "zero_rated": "3", "exempt": "4", "non_billable": "0"}[
            treatment
        ],
        "goods_or_service_indicator": "2" if item_kind == "service" else "1",
    }
    item_codes = _item_codes(line.get("item_codes", []))
    if item_codes:
        result["item_codes"] = item_codes
    if result["goods_or_service_indicator"] not in {"1", "2"}:
        raise MappingError(
            "item_kind_invalid",
            f"La línea {identifier} no dice si es un bien o un servicio",
            "Revisa el tipo del producto e inténtalo otra vez.",
        )
    if document_type == "41" and result["billing_indicator"] == "0":
        raise MappingError(
            "purchase_line_non_billable",
            "El Comprobante de Compras (E41) no admite líneas no facturables",
            "Usa una línea facturable o exenta e inténtalo otra vez.",
        )
    additional = line.get("additional_tax_codes")
    if line.get("additional_tax"):
        additional = list(additional or []) + [line["additional_tax"]]
    if additional:
        if document_type in {"43", "46", "47"}:
            raise MappingError(
                "additional_tax_unsupported",
                f"El tipo E{document_type} no admite impuestos adicionales",
                "Quita el impuesto adicional de la línea e inténtalo otra vez.",
            )
        normalized = []
        for code in additional:
            if isinstance(code, dict):
                code = code.get("kind") or code.get("code")
            if str(code) not in {"legal_tip", "001", "002", "003", "004", "005"}:
                raise MappingError(
                    "additional_tax_invalid",
                    "La DGII no admite ese impuesto adicional",
                    "Usa la propina legal o quita el impuesto e inténtalo otra vez.",
                )
            normalized.append("001" if str(code) == "legal_tip" else str(code))
        result["additional_tax_codes"] = normalized
    return result


def _allocations(snapshot: dict) -> list[dict]:
    allocations = snapshot.get("payment_allocations") or []
    if not isinstance(allocations, list):
        raise MappingError(
            "payment_allocations_invalid",
            "Las formas de pago no son válidas",
            "Revisa los pagos de la factura e inténtalo otra vez.",
        )
    grouped: dict[str, Decimal] = {}
    for allocation in allocations:
        method = PAYMENT_METHODS.get(str(allocation.get("method") or "").lower())
        if method is None:
            raise MappingError(
                "payment_method_invalid",
                "Una forma de pago no tiene código de la DGII (del 1 al 8)",
                "Elige la forma de pago para la DGII del método de pago e inténtalo otra vez.",
            )
        amount = _decimal(allocation.get("amount"), 2, "monto del pago")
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
    return [
        {"method": method, "amount": format(amount.quantize(Decimal("0.01")), "f")}
        for method, amount in sorted(grouped.items())
    ]


def _payment_type(snapshot: dict, *, optional: bool = False) -> str | None:
    value = snapshot.get("payment_type")
    if optional and value in (None, False, ""):
        if snapshot.get("payment_due"):
            raise MappingError(
                "payment_due_unexpected",
                "Solo un pago a crédito lleva fecha de vencimiento",
                "Usa un plazo de pago a crédito o quita la fecha.",
            )
        return None
    if value is None:
        value = None if optional else "1"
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


def _shared(
    snapshot: dict, *, adjustment: bool = False, allow_discounts: bool = True, allow_payment_due: bool = True
) -> dict:
    result = {}
    if allow_payment_due and snapshot.get("payment_due"):
        result["payment_due_on"] = _date(snapshot["payment_due"], "fecha de vencimiento del pago")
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
    result.update(
        {
            "income_type": str(snapshot.get("income_type") or "01"),
            "payment_type": _payment_type(snapshot),
            "lines": [
                _line(line, document_type=document_type, adjustment=adjustment) for line in snapshot.get("lines", [])
            ],
        }
    )
    if not result["lines"]:
        raise MappingError(
            "empty_invoice",
            f"El comprobante E{document_type} necesita al menos una línea",
            "Añade una línea e inténtalo otra vez.",
        )
    allocations = _allocations(snapshot)
    if allocations and document_type != "34":
        result["payment_allocations"] = allocations
    return result


def _purchase_snapshot(snapshot: dict) -> dict:
    currency, _foreign = _currency(snapshot)
    result = {"currency": currency, **_shared(snapshot, allow_discounts=False)}
    supplier = snapshot.get("supplier") or {}
    municipality_code = _dgii_location_code(supplier.get("municipality_code"), "municipio")
    province_code = _dgii_location_code(supplier.get("province_code"), "provincia")
    if (
        municipality_code
        and province_code
        and (
            province_code == "000000"
            or province_code[2:] != "0000"
            or municipality_code[:2] != province_code[:2]
            or municipality_code == province_code
        )
    ):
        raise MappingError(
            "supplier_location_codes_mismatch",
            "Los códigos de municipio y provincia del proveedor no corresponden entre sí",
            "Elige de la Tabla III de la DGII un municipio que pertenezca a la provincia indicada.",
        )
    result["supplier"] = {
        "identity_number": _tax_id(supplier.get("identity_number"), "RNC o cédula del proveedor"),
        "legal_name": _text(supplier.get("legal_name"), "razón social del proveedor", 150),
    }
    optional_supplier_fields = (
        ("contact_name", supplier.get("contact_name")),
        ("email", supplier.get("email")),
        ("address", supplier.get("address")),
        ("municipality_code", municipality_code),
        ("province_code", province_code),
        ("internal_code", supplier.get("internal_code")),
    )
    for key, value in optional_supplier_fields:
        if value not in (None, False, ""):
            maximum = {"contact_name": 80, "email": 80, "address": 100, "internal_code": 20}.get(key)
            result["supplier"][key] = _text(value, key.replace("_", " "), maximum) if maximum else value
    result["payment_type"] = _payment_type(snapshot)
    allocations = _allocations(snapshot)
    if allocations:
        result["payment_allocations"] = allocations
    result["lines"] = []
    for line in snapshot.get("lines", []):
        projected = _line(line, document_type="41")
        withholding_result = {}
        for key, target in (("itbis_withheld", "itbis_amount"), ("income_tax_withheld", "income_tax_amount")):
            value = line.get(key)
            if value is not None:
                amount = _decimal(value, 2, "ITBIS retenido" if target == "itbis_amount" else "ISR retenido")
                if (
                    target == "income_tax_amount"
                    and Decimal(amount) > 0
                    and projected["goods_or_service_indicator"] != "2"
                ):
                    raise MappingError(
                        "income_tax_withholding_not_applicable",
                        "La retención de ISR del Comprobante de Compras (E41) solo aplica a servicios",
                        "Usa un producto de tipo servicio para retener ISR o corrige la retención de la línea.",
                    )
                if Decimal(amount) != 0 or target == "itbis_amount":
                    withholding_result[target] = amount
        projected["withholding"] = withholding_result
        result["lines"].append(projected)
    if not result["lines"]:
        raise MappingError(
            "empty_invoice",
            "El Comprobante de Compras (E41) necesita al menos una línea",
            "Añade una línea e inténtalo otra vez.",
        )
    return result


def _minor_expense_snapshot(snapshot: dict) -> dict:
    currency, _foreign = _currency(snapshot)
    result = {"currency": currency, **_shared(snapshot, allow_discounts=False, allow_payment_due=False)}
    if snapshot.get("payment_type") not in (None, False, ""):
        result["payment_type"] = _payment_type(snapshot, optional=True)
    result["lines"] = [_line(line, document_type="43") for line in snapshot.get("lines", [])]
    for line in result["lines"]:
        if line["billing_indicator"] != "4":
            raise MappingError(
                "minor_expense_tax_invalid",
                "Las líneas del Comprobante para Gastos Menores (E43) deben ser exentas",
                "Usa un impuesto exento en cada línea.",
            )
    if not result["lines"]:
        raise MappingError(
            "empty_invoice",
            "El Comprobante para Gastos Menores (E43) necesita al menos una línea",
            "Añade una línea e inténtalo otra vez.",
        )
    return result


def _special_or_government_or_export(snapshot: dict, document_type: str) -> dict:
    result = _sales_snapshot(snapshot, document_type, project_buyer=False)
    if document_type == "44":
        buyer = snapshot.get("buyer") or {}
        kind = buyer.get("identity_kind") or "domestic"
        if kind == "domestic":
            result["buyer"] = {
                "identity_kind": "domestic",
                "tax_id": _tax_id(buyer.get("tax_id"), "RNC o cédula del cliente"),
                "legal_name": _text(buyer.get("legal_name"), "razón social del cliente", 150),
            }
        elif kind == "foreign_diplomat":
            result["buyer"] = {
                "identity_kind": "foreign_diplomat",
                "foreign_identifier": _text(buyer.get("foreign_identifier"), "identificación del diplomático", 20),
                "legal_name": _text(buyer.get("legal_name"), "nombre del diplomático", 150),
            }
        else:
            raise MappingError(
                "special_regime_buyer_invalid",
                "El Comprobante para Regímenes Especiales (E44) necesita un contribuyente dominicano "
                "o un diplomático extranjero",
                "Elige la identidad del comprador E44 en el contacto e inténtalo otra vez.",
            )
        for line in result["lines"]:
            if line["billing_indicator"] != "4":
                raise MappingError(
                    "special_regime_tax_invalid",
                    "Las líneas del Comprobante para Regímenes Especiales (E44) deben ser exentas",
                    "Usa un impuesto exento en cada línea.",
                )
        eligibility = snapshot.get("special_regime_basis")
        if (
            not isinstance(eligibility, dict)
            or eligibility.get("basis_kind") not in SPECIAL_REGIME_BASIS_KINDS
            or not isinstance(eligibility.get("authority_reference"), str)
            or not eligibility["authority_reference"].strip()
        ):
            raise MappingError(
                "special_regime_eligibility_missing",
                "Falta la base legal del Comprobante para Regímenes Especiales (E44)",
                "Escribe la base legal y su referencia en la factura e inténtalo otra vez.",
            )
        result["caller_declared_eligibility"] = dict(eligibility)
        result["caller_declared_eligibility"]["authority_reference"] = eligibility["authority_reference"].strip()
    elif document_type == "45":
        government_buyer = _buyer(snapshot, required=True)
        result["government_customer"] = government_buyer.get("buyer", government_buyer)
        entity_kind = snapshot.get("government_entity_kind")
        authority = snapshot.get("government_authority_reference")
        if entity_kind not in GOVERNMENT_KINDS or not isinstance(authority, str) or not authority.strip():
            raise MappingError(
                "government_eligibility_invalid",
                "Falta la clasificación gubernamental de la Factura Gubernamental (E45)",
                "Elige la entidad gubernamental y escribe su referencia en la factura e inténtalo otra vez.",
            )
        result["government_eligibility"] = {"entity_kind": entity_kind, "authority_reference": authority.strip()}
    else:
        buyer = snapshot.get("buyer") or {}
        result["export_customer"] = {
            "identity_kind": "foreign",
            "foreign_identifier": _text(buyer.get("foreign_identifier"), "identificación del cliente del exterior", 20),
            "legal_name": _text(buyer.get("legal_name"), "razón social del cliente del exterior", 150),
        }
        eligibility = snapshot.get("export_eligibility")
        if (
            not isinstance(eligibility, dict)
            or eligibility.get("exporter_kind") not in {"national_exporter", "free_zone_business"}
            or not isinstance(eligibility.get("authority_reference"), str)
            or not eligibility["authority_reference"].strip()
        ):
            raise MappingError(
                "export_eligibility_invalid",
                "Falta la clasificación de exportador de la Factura de Exportación (E46)",
                "Elige la clasificación de exportador y escribe su referencia en la factura e inténtalo otra vez.",
            )
        result["export_eligibility"] = dict(eligibility)
        result["export_eligibility"]["authority_reference"] = eligibility["authority_reference"].strip()
        for line in result["lines"]:
            if line["billing_indicator"] != "3":
                raise MappingError(
                    "export_tax_invalid",
                    "Las líneas de la Factura de Exportación (E46) deben llevar ITBIS tasa cero",
                    "Usa un impuesto de tasa cero en cada línea.",
                )
    return result


def _foreign_payment_snapshot(snapshot: dict) -> dict:
    currency, _foreign = _currency(snapshot)
    result = {"currency": currency, **_shared(snapshot, allow_discounts=False)}
    if snapshot.get("payment_type") not in (None, False, ""):
        result["payment_type"] = _payment_type(snapshot, optional=True)
    allocations = _allocations(snapshot)
    if allocations:
        result["payment_allocations"] = allocations
    payee = snapshot.get("foreign_payee") or {}
    result["foreign_payee"] = {
        "foreign_identifier": _text(
            payee.get("foreign_identifier"), "identificación del beneficiario del exterior", 20
        ),
        "legal_name": _text(payee.get("legal_name"), "nombre del beneficiario del exterior", 150),
    }
    withholding_basis = snapshot.get("withholding_basis")
    if (
        not isinstance(withholding_basis, dict)
        or withholding_basis.get("basis_kind") != "dominican_source_income"
        or not isinstance(withholding_basis.get("authority_reference"), str)
        or not withholding_basis["authority_reference"].strip()
    ):
        raise MappingError(
            "withholding_basis_invalid",
            "Falta la referencia legal de la retención del Comprobante para Pagos al Exterior (E47)",
            "Escribe la referencia legal de la retención en la factura e inténtalo otra vez.",
        )
    result["withholding_basis"] = dict(withholding_basis)
    result["withholding_basis"]["authority_reference"] = withholding_basis["authority_reference"].strip()
    result["lines"] = []
    for line in snapshot.get("lines", []):
        projected = _line(line, document_type="47")
        if projected["billing_indicator"] != "4":
            raise MappingError(
                "foreign_payment_tax_invalid",
                "Las líneas del Comprobante para Pagos al Exterior (E47) deben ser exentas",
                "Usa un impuesto exento en cada línea.",
            )
        if projected["goods_or_service_indicator"] != "2":
            raise MappingError(
                "foreign_payment_requires_service",
                "Cada línea del Comprobante para Pagos al Exterior (E47) debe ser un servicio",
                "Selecciona un producto de servicio para cada línea del Comprobante para Pagos al Exterior (E47).",
            )
        income_tax = _decimal(line.get("income_tax_withheld", "0.00"), 2, "ISR retenido")
        projected["income_tax_withheld"] = income_tax
        result["lines"].append(projected)
    if not result["lines"]:
        raise MappingError(
            "empty_invoice",
            "El Comprobante para Pagos al Exterior (E47) necesita al menos una línea",
            "Añade una línea e inténtalo otra vez.",
        )
    return result


def _invoice_error(code: str, message: str, action: str):
    raise MappingError(code, message, action)


def _invoice_request(snapshot: dict, document_type: str) -> dict:
    """Map an E31/E32 Odoo snapshot to the canonical Invoice request."""
    if snapshot.get("currency", "DOP") != "DOP":
        _invoice_error(
            "invoice_currency_unsupported",
            "La emisión canónica de facturas solo admite pesos dominicanos",
            "Usa pesos dominicanos hasta que Timbro admita facturas en otra moneda.",
        )
    source_id = _text(snapshot.get("source_id"), "referencia de la factura", 128)
    source_version = _text(snapshot.get("source_version"), "versión de la factura", 128)
    request = {
        "invoiceReference": source_id,
        "type": f"E{document_type}",
        "source": {"id": source_id, "version": source_version},
        "currency": "DOP",
        "incomeType": _text(snapshot.get("income_type") or "01", "tipo de ingreso", 2),
        "pdfLayout": "receipt80mm" if document_type == "32" else "a4",
    }

    buyer = snapshot.get("buyer") or {}
    identity_kind = buyer.get("identity_kind")
    supported_buyer_fields = {"identity_kind", "tax_id", "legal_name"}
    supported_buyer_fields.update({"email", "address"} if document_type == "31" else {"foreign_identifier"})
    if any(value not in (None, False, "", []) for key, value in buyer.items() if key not in supported_buyer_fields):
        _invoice_error(
            "invoice_buyer_field_unsupported",
            "La factura canónica todavía no admite todos los datos del cliente",
            "Quita los datos adicionales del cliente o espera a que Timbro los admita.",
        )
    if document_type == "31":
        if identity_kind not in (None, "domestic"):
            _invoice_error(
                "invoice_buyer_unsupported",
                "La Factura de Crédito Fiscal (E31) necesita un cliente dominicano identificado",
                "Elige un cliente con RNC o cédula dominicana.",
            )
        request["buyer"] = {
            "taxId": _tax_id(buyer.get("tax_id"), "RNC o cédula del cliente"),
            "legalName": _text(buyer.get("legal_name"), "razón social del cliente", 150),
        }
        for source_key, target_key, maximum, label in (
            ("email", "email", 80, "correo del cliente"),
            ("address", "address", 100, "dirección del cliente"),
        ):
            value = buyer.get(source_key)
            if value not in (None, False, ""):
                request["buyer"][target_key] = _text(value, label, maximum)
    elif identity_kind == "domestic" or (identity_kind is None and buyer.get("tax_id")):
        request["buyer"] = {
            "kind": "domestic",
            "taxId": _tax_id(buyer.get("tax_id"), "RNC o cédula del cliente"),
            "legalName": _text(buyer.get("legal_name"), "razón social del cliente", 150),
        }
    elif identity_kind == "foreign":
        request["buyer"] = {
            "kind": "foreign",
            "foreignId": _text(buyer.get("foreign_identifier"), "identificación extranjera del cliente", 20),
            "legalName": _text(buyer.get("legal_name"), "razón social del cliente", 150),
        }
    elif identity_kind in (None, "anonymous"):
        pass
    else:
        _invoice_error(
            "invoice_buyer_unsupported",
            "El tipo de identidad del cliente no se admite en la Factura de Consumo (E32)",
            "Usa un consumidor final, un cliente dominicano o un cliente extranjero.",
        )

    payment_type = _payment_type(snapshot)
    if payment_type == "1":
        terms = {"type": "immediate"}
        allocations = []
        for allocation in _allocations(snapshot):
            method = INVOICE_PAYMENT_METHODS.get(allocation["method"])
            if method is None:
                _invoice_error(
                    "payment_method_invalid",
                    "La forma de pago no se admite en la factura",
                    "Revisa las formas de pago e inténtalo otra vez.",
                )
            allocations.append({"method": method, "amount": allocation["amount"]})
        if allocations:
            terms["allocations"] = allocations
    elif payment_type == "2":
        terms = {"type": "credit", "dueOn": _date(snapshot.get("payment_due"), "fecha de vencimiento del pago")}
    else:
        terms = {"type": "free"}
    request["paymentTerms"] = terms

    items = []
    for line in snapshot.get("lines", []):
        identifier = _text(line.get("source_line_id"), "referencia de la línea", 80)
        description = _text(line.get("description"), "descripción de la línea", 80)
        if line.get("item_codes"):
            _invoice_error(
                "invoice_item_codes_unsupported",
                f"Los códigos adicionales del artículo {identifier} todavía no se admiten en la factura canónica",
                "Quita los códigos adicionales del artículo antes de emitir esta factura.",
            )
        treatment = str(line.get("tax_treatment") or "")
        if treatment not in TAX_TREATMENTS:
            _invoice_error(
                "tax_treatment_missing",
                f"Una línea de la factura no tiene tratamiento fiscal reconocido: {identifier}",
                "Revisa el impuesto configurado en cada línea.",
            )
        unit_code = str(line.get("measurement_unit") or "43")
        unit = INVOICE_UNITS.get(unit_code)
        if unit is None:
            _invoice_error(
                "invoice_unit_unsupported",
                f"La unidad de medida «{unit_code}» todavía no se puede emitir como factura",
                "Configura una unidad equivalente a unidad, kilogramo, litro, metro o pieza.",
            )
        kind = str(line.get("item_kind") or "good")
        if kind not in {"good", "service"}:
            _invoice_error("item_kind_invalid", "El tipo de artículo no es válido", "Revisa el producto de la línea.")
        gross_price = line.get("gross_unit_price")
        price = gross_price if gross_price is not None else line.get("unit_price")
        tax_kind = {
            "itbis_18": "itbis_18",
            "itbis_16": "itbis_16",
            "zero_rated": "zero_rated",
            "exempt": "exempt",
            "non_billable": "non_billable",
        }[treatment]
        tax = {"kind": tax_kind}
        if treatment in {"itbis_18", "itbis_16"}:
            tax["included"] = gross_price is not None
        item = {
            "id": identifier,
            "description": description,
            "quantity": _positive_decimal(line.get("quantity"), 2, f"cantidad de la línea {identifier}"),
            "unit": unit,
            "kind": kind,
            "unitPrice": _decimal(price, 4, f"precio de la línea {identifier}"),
            "tax": tax,
        }
        additional = [
            (entry.get("kind") or entry.get("code")) if isinstance(entry, dict) else entry
            for entry in (line.get("additional_tax_codes") or [])
        ]
        if line.get("additional_tax"):
            additional.append(line["additional_tax"])
        additional = list(dict.fromkeys("001" if str(entry) == "legal_tip" else str(entry) for entry in additional))
        if additional:
            if len(additional) != 1 or additional[0] != "001":
                _invoice_error(
                    "additional_tax_unsupported",
                    f"El impuesto adicional de la línea {identifier} no se admite en E{document_type}",
                    "Quita los impuestos adicionales distintos de la propina legal.",
                )
            item["legalTip"] = True
        items.append(item)
    if not items:
        _invoice_error(
            "empty_invoice", "La factura necesita al menos una línea", "Añade una línea e inténtalo otra vez."
        )
    request["items"] = items
    request["expectedTotals"] = {
        "net": format(_snapshot_money(snapshot.get("amount_untaxed")), ".2f"),
        "tax": format(_snapshot_money(snapshot.get("amount_tax")), ".2f"),
        "total": format(_snapshot_money(snapshot.get("amount_total")), ".2f"),
        "nonBillable": format(_snapshot_money(snapshot.get("amount_non_billable")), ".2f"),
    }
    return request


def _invoice_note_request(snapshot: dict, document_type: str) -> dict:
    if document_type not in {"33", "34"}:
        raise MappingError(
            "invoice_note_type_invalid", "El tipo de nota no es válido", "Revisa el tipo de comprobante."
        )
    if snapshot.get("currency", "DOP") != "DOP":
        _invoice_error(
            "invoice_currency_unsupported",
            "La emisión canónica de notas solo admite pesos dominicanos",
            "Usa pesos dominicanos hasta que Timbro admita notas en otra moneda.",
        )
    original_id = snapshot.get("affected_operation_id")
    if not original_id or not UUID_RE.fullmatch(str(original_id)):
        _invoice_error(
            "affected_operation_missing",
            "La nota necesita la factura original aceptada por Timbro",
            "Relaciona la nota con la factura original e inténtalo otra vez.",
        )
    correction = str(
        snapshot.get("adjustment_correction") or ("cancel" if document_type == "34" else "correct_amounts")
    )
    modification_code = {
        "correct_text": "2",
        "correct_amounts": "3",
        "cancel": "1",
    }.get(correction)
    allowed = {"33": {"2", "3"}, "34": {"1", "2", "3"}}[document_type]
    if modification_code not in allowed:
        _invoice_error(
            "adjustment_correction_invalid",
            "Ese tipo de corrección no se admite en este comprobante",
            "Elige otro tipo de corrección e inténtalo otra vez.",
        )

    normalized = dict(snapshot)
    normalized_lines = []
    for line in snapshot.get("lines", []):
        item = {
            **line,
            "unit_price": _decimal(
                line.get("unit_price"),
                4,
                f"precio de la línea {line.get('source_line_id') or ''}",
                absolute=True,
            ),
        }
        if line.get("gross_unit_price") is not None:
            item["gross_unit_price"] = _decimal(
                line["gross_unit_price"],
                4,
                f"precio bruto de la línea {line.get('source_line_id') or ''}",
                absolute=True,
            )
        normalized_lines.append(item)
    normalized["lines"] = normalized_lines
    normalized.pop("buyer", None)
    request = _invoice_request(normalized, "32")
    request["type"] = f"E{document_type}"
    request["pdfLayout"] = "a4"
    request["originalInvoiceId"] = str(original_id)
    request["modificationCode"] = modification_code
    request["reason"] = _text(snapshot.get("adjustment_reason"), "motivo de la corrección", 90)
    request.pop("buyer", None)
    if document_type == "34" and request["paymentTerms"]["type"] == "immediate":
        request["paymentTerms"].pop("allocations", None)
    return request


def _invoice_purchase_request(snapshot: dict) -> dict:
    """Map a supported E41 purchase snapshot to the canonical Invoice contract."""
    if snapshot.get("currency", "DOP") != "DOP":
        _invoice_error(
            "invoice_currency_unsupported",
            "La emisión canónica de facturas solo admite pesos dominicanos",
            "Usa pesos dominicanos hasta que Timbro admita facturas en otra moneda.",
        )
    source_id = _text(snapshot.get("source_id"), "referencia de la factura", 128)
    source_version = _text(snapshot.get("source_version"), "versión de la factura", 128)
    purchase = _purchase_snapshot(snapshot)
    supplier = purchase["supplier"]
    request_supplier = {
        "taxId": supplier["identity_number"],
        "legalName": supplier["legal_name"],
    }
    for key in ("contact_name", "email", "address", "municipality_code", "province_code", "internal_code"):
        if supplier.get(key):
            request_supplier[
                {
                    "contact_name": "contactName",
                    "municipality_code": "municipalityCode",
                    "province_code": "provinceCode",
                    "internal_code": "internalCode",
                }.get(key, key)
            ] = supplier[key]

    payment_type = purchase["payment_type"]
    if payment_type == "1":
        terms = {"type": "immediate"}
        allocations = []
        for allocation in purchase.get("payment_allocations", []):
            method = INVOICE_PAYMENT_METHODS.get(allocation["method"])
            if method is None:
                _invoice_error(
                    "payment_method_invalid",
                    "La forma de pago no se admite en la factura",
                    "Revisa las formas de pago e inténtalo otra vez.",
                )
            allocations.append({"method": method, "amount": allocation["amount"]})
        if allocations:
            terms["allocations"] = allocations
    elif payment_type == "2":
        terms = {"type": "credit", "dueOn": _date(snapshot.get("payment_due"), "fecha de vencimiento del pago")}
    else:
        terms = {"type": "free"}

    items = []
    for line in purchase["lines"]:
        identifier = _text(line.get("source_line_id"), "referencia de la línea", 80)
        unit = INVOICE_UNITS.get(str(line["measurement_unit"]))
        if unit is None:
            _invoice_error(
                "invoice_unit_unsupported",
                f"La unidad de medida «{line['measurement_unit']}» todavía no se puede emitir como factura",
                "Configura una unidad equivalente a unidad, kilogramo, litro, metro o pieza.",
            )
        tax_kind = line["billing_indicator"]
        tax = {"1": "itbis_18", "2": "itbis_16", "3": "zero_rated", "4": "exempt"}.get(tax_kind)
        if tax is None:
            _invoice_error("purchase_line_non_billable", "E41 no admite líneas no facturables", "Corrige la línea.")
        item = {
            "id": identifier,
            "description": _text(line.get("name"), f"descripción de la línea {identifier}", 80),
            "quantity": _positive_decimal(line.get("quantity"), 2, f"cantidad de la línea {identifier}"),
            "unit": unit,
            "kind": "service" if line["goods_or_service_indicator"] == "2" else "good",
            "unitPrice": _decimal(line.get("unit_price"), 4, f"precio de la línea {identifier}"),
            "tax": {"kind": tax},
        }
        item_codes = [{"typeCode": code["type_code"], "code": code["code"]} for code in line.get("item_codes", [])]
        if item_codes:
            item["itemCodes"] = item_codes
        withholding = line.get("withholding") or {}
        if withholding:
            item["withholding"] = {
                key: withholding[source_key]
                for source_key, key in (("itbis_amount", "itbisAmount"), ("income_tax_amount", "incomeTaxAmount"))
                if source_key in withholding
            }
        items.append(item)
    if not items:
        _invoice_error("empty_invoice", "El Comprobante de Compras necesita al menos una línea", "Añade una línea.")

    return {
        "invoiceReference": source_id,
        "type": "E41",
        "source": {"id": source_id, "version": source_version},
        "currency": "DOP",
        "paymentTerms": terms,
        "supplier": request_supplier,
        "items": items,
        "pdfLayout": "receipt80mm",
        "expectedTotals": {
            "net": format(_snapshot_money(snapshot.get("amount_untaxed")), ".2f"),
            "tax": format(_snapshot_money(snapshot.get("amount_tax")), ".2f"),
            "total": format(_snapshot_money(snapshot.get("amount_total")), ".2f"),
            "nonBillable": format(_snapshot_money(snapshot.get("amount_non_billable")), ".2f"),
        },
    }


def _invoice_government_request(snapshot: dict) -> dict:
    """Map a centrally numbered E45 move to the canonical Invoice contract."""
    if snapshot.get("currency", "DOP") != "DOP":
        _invoice_error(
            "invoice_currency_unsupported",
            "La emisión canónica de facturas solo admite pesos dominicanos",
            "Usa pesos dominicanos hasta que Timbro admita facturas en otra moneda.",
        )
    source_id = _text(snapshot.get("source_id"), "referencia de la factura", 128)
    source_version = _text(snapshot.get("source_version"), "versión de la factura", 128)
    sale = _sales_snapshot(snapshot, "45", project_buyer=False)
    buyer = _buyer(snapshot, required=True)
    if buyer.get("identity_kind") != "domestic":
        _invoice_error(
            "government_buyer_invalid",
            "La Factura Gubernamental (E45) necesita un cliente dominicano identificado",
            "Elige un cliente con RNC o cédula dominicana.",
        )
    entity_kind = snapshot.get("government_entity_kind")
    authority = snapshot.get("government_authority_reference")
    if entity_kind not in GOVERNMENT_KINDS or not isinstance(authority, str) or not authority.strip():
        _invoice_error(
            "government_eligibility_invalid",
            "Falta la clasificación gubernamental de la Factura Gubernamental (E45)",
            "Elige la entidad gubernamental y escribe su referencia en la factura e inténtalo otra vez.",
        )

    if sale["payment_type"] == "1":
        terms = {"type": "immediate"}
        allocations = []
        for allocation in sale.get("payment_allocations", []):
            method = INVOICE_PAYMENT_METHODS.get(allocation["method"])
            if method is None:
                _invoice_error(
                    "payment_method_invalid",
                    "La forma de pago no se admite en la factura",
                    "Revisa las formas de pago e inténtalo otra vez.",
                )
            allocations.append({"method": method, "amount": allocation["amount"]})
        if allocations:
            terms["allocations"] = allocations
    elif sale["payment_type"] == "2":
        terms = {"type": "credit", "dueOn": _invoice_date(snapshot.get("payment_due"), "fecha de vencimiento del pago")}
    else:
        terms = {"type": "free"}

    item_tax = {"1": "itbis_18", "2": "itbis_16", "3": "zero_rated", "4": "exempt", "0": "non_billable"}
    item_unit = {"43": "unit", "21": "kilogram", "24": "litre", "26": "metre", "34": "piece"}
    items = []
    for raw_line, line in zip(snapshot.get("lines", []), sale["lines"], strict=True):
        identifier = line["source_line_id"]
        unit = item_unit.get(str(line["measurement_unit"]))
        tax_kind = item_tax.get(str(line["billing_indicator"]))
        if unit is None:
            _invoice_error(
                "invoice_unit_unsupported",
                f"La unidad de medida «{line['measurement_unit']}» todavía no se puede emitir como factura",
                "Configura una unidad equivalente a unidad, kilogramo, litro, metro o pieza.",
            )
        if tax_kind is None:
            _invoice_error(
                "tax_treatment_missing",
                f"La línea {identifier} no tiene un impuesto admitido",
                "Revisa el impuesto de la línea.",
            )
        item = {
            "id": identifier,
            "description": line["name"],
            "quantity": line["quantity"],
            "unit": unit,
            "kind": "service" if line["goods_or_service_indicator"] == "2" else "good",
            "unitPrice": _decimal(
                raw_line.get("gross_unit_price") or line["unit_price"], 4, f"precio de la línea {identifier}"
            ),
            "tax": {"kind": tax_kind},
        }
        if tax_kind in {"itbis_18", "itbis_16"}:
            item["tax"]["included"] = raw_line.get("gross_unit_price") is not None
        item_codes = [{"typeCode": code["type_code"], "code": code["code"]} for code in line.get("item_codes", [])]
        if item_codes:
            item["itemCodes"] = item_codes
        if line.get("additional_tax_codes"):
            if line["additional_tax_codes"] != ["001"]:
                _invoice_error(
                    "additional_tax_unsupported",
                    f"El impuesto adicional de la línea {identifier} no se admite en E45",
                    "Quita los impuestos adicionales distintos de la propina legal.",
                )
            item["legalTip"] = True
        items.append(item)

    request = {
        "invoiceReference": source_id,
        "type": "E45",
        "source": {"id": source_id, "version": source_version},
        "currency": "DOP",
        "paymentTerms": terms,
        "buyer": {
            "taxId": buyer["buyer"]["tax_id"],
            "legalName": buyer["buyer"]["legal_name"],
        },
        "governmentEligibility": {"entityKind": entity_kind, "authorityReference": authority.strip()},
        "items": items,
        "pdfLayout": "a4",
        "expectedTotals": {
            "net": format(_snapshot_money(snapshot.get("amount_untaxed")), ".2f"),
            "tax": format(_snapshot_money(snapshot.get("amount_tax")), ".2f"),
            "total": format(_snapshot_money(snapshot.get("amount_total")), ".2f"),
            "nonBillable": format(_snapshot_money(snapshot.get("amount_non_billable")), ".2f"),
        },
    }
    if snapshot.get("income_type"):
        request["incomeType"] = _text(snapshot["income_type"], "tipo de ingreso", 2)
    optional_buyer_fields = {
        "contact_name": "contactName",
        "email": "email",
        "address": "address",
        "municipality_code": "municipalityCode",
        "province_code": "provinceCode",
        "purchase_order_number": "purchaseOrderNumber",
        "internal_code": "internalCode",
    }
    for source_key, target_key in optional_buyer_fields.items():
        if source_key in buyer["buyer"]:
            request["buyer"][target_key] = buyer["buyer"][source_key]
    for source_key, target_key, label in (
        ("delivery_on", "deliveryOn", "fecha de entrega"),
        ("purchase_order_on", "purchaseOrderOn", "fecha de la orden de compra"),
    ):
        if buyer["buyer"].get(source_key):
            request["buyer"][target_key] = _invoice_date(buyer["buyer"][source_key], label)
    return request


def _invoice_special_regime_request(snapshot: dict) -> dict:
    """Map a centrally numbered E44 move to the canonical Invoice contract."""
    source_id = _text(snapshot.get("source_id"), "referencia de la factura", 128)
    source_version = _text(snapshot.get("source_version"), "versión de la factura", 128)
    sale = _sales_snapshot(snapshot, "44", project_buyer=False)
    rate, foreign = _invoice_currency(snapshot)
    buyer = snapshot.get("buyer") or {}
    buyer_kind = buyer.get("identity_kind") or "domestic"
    if buyer_kind == "domestic":
        request_buyer = {
            "kind": "domestic",
            "taxId": _tax_id(buyer.get("tax_id"), "RNC o cédula del cliente"),
            "legalName": _text(buyer.get("legal_name"), "razón social del cliente", 150),
        }
    elif buyer_kind == "foreign_diplomat":
        request_buyer = {
            "kind": "foreign_diplomat",
            "foreignId": _text(buyer.get("foreign_identifier"), "identificación del diplomático", 20),
            "legalName": _text(buyer.get("legal_name"), "nombre del diplomático", 150),
        }
    else:
        _invoice_error(
            "invoice_buyer_unsupported",
            "El Comprobante para Regímenes Especiales (E44) necesita un comprador dominicano o diplomático",
            "Elige una identidad admitida para el comprador E44.",
        )

    eligibility = snapshot.get("special_regime_basis")
    if (
        not isinstance(eligibility, dict)
        or eligibility.get("basis_kind") not in {"special_law", "ratified_contract", "ratified_agreement"}
        or not isinstance(eligibility.get("authority_reference"), str)
        or not eligibility["authority_reference"].strip()
    ):
        _invoice_error(
            "special_regime_eligibility_missing",
            "Falta la base legal del Comprobante para Regímenes Especiales (E44)",
            "Escribe la base legal y su referencia en la factura e inténtalo otra vez.",
        )
    request_eligibility = {
        "basisKind": eligibility["basis_kind"],
        "authorityReference": eligibility["authority_reference"].strip(),
    }

    items = []
    for line in sale["lines"]:
        if line["billing_indicator"] != "4":
            _invoice_error(
                "special_regime_tax_invalid",
                "Las líneas del Comprobante para Regímenes Especiales (E44) deben ser exentas",
                "Usa un impuesto exento en cada línea.",
            )
        item = _invoice_line_item(line, rate)
        additional_codes = [str(code) for code in line.get("additional_tax_codes", [])]
        if additional_codes:
            if len(additional_codes) > 2 or any(
                code not in {"001", "002", "003", "004", "005"} for code in additional_codes
            ):
                _invoice_error(
                    "special_regime_additional_tax_invalid",
                    "E44 admite hasta dos códigos válidos de impuestos adicionales por línea",
                    "Revisa los impuestos adicionales de cada línea.",
                )
            item["additionalTaxCodes"] = additional_codes
        items.append(item)
    if not items:
        _invoice_error(
            "empty_invoice", "El Comprobante para Regímenes Especiales necesita al menos una línea", "Añade una línea."
        )

    payment_type = sale["payment_type"]
    if payment_type == "1":
        terms = {"type": "immediate"}
        allocations = []
        for allocation in sale.get("payment_allocations", []):
            method = INVOICE_PAYMENT_METHODS.get(allocation["method"])
            if method is None:
                _invoice_error(
                    "payment_method_invalid",
                    "La forma de pago no se admite en la factura",
                    "Revisa las formas de pago e inténtalo otra vez.",
                )
            allocations.append(
                {"method": method, "amount": format(_invoice_amount_in_dop(allocation["amount"], rate), ".2f")}
            )
        if allocations:
            terms["allocations"] = allocations
    elif payment_type == "2":
        terms = {"type": "credit", "dueOn": _invoice_date(snapshot.get("payment_due"), "fecha de vencimiento del pago")}
    else:
        terms = {"type": "free"}

    request = {
        "invoiceReference": source_id,
        "type": "E44",
        "source": {"id": source_id, "version": source_version},
        "currency": "DOP",
        "incomeType": _text(sale.get("income_type") or "01", "tipo de ingreso", 2),
        "paymentTerms": terms,
        "buyer": request_buyer,
        "eligibility": request_eligibility,
        "items": items,
        "pdfLayout": "a4",
        "expectedTotals": _invoice_expected_totals(snapshot, rate),
    }
    if foreign:
        request["foreignCurrency"] = foreign
    return request


def _invoice_export_request(snapshot: dict) -> dict:
    """Map a centrally numbered E46 move to the canonical Invoice contract."""
    source_id = _text(snapshot.get("source_id"), "referencia de la factura", 128)
    source_version = _text(snapshot.get("source_version"), "versión de la factura", 128)
    sale = _sales_snapshot(snapshot, "46", project_buyer=False)
    rate, foreign = _invoice_currency(snapshot)
    buyer = snapshot.get("buyer") or {}
    if buyer.get("identity_kind") != "foreign":
        _invoice_error(
            "export_buyer_invalid",
            "La Factura de Exportación (E46) necesita un cliente extranjero identificado",
            "Elige un cliente extranjero con nombre e identificación.",
        )
    request_buyer = {
        "kind": "foreign",
        "foreignId": _text(buyer.get("foreign_identifier"), "identificación del cliente del exterior", 20),
        "legalName": _text(buyer.get("legal_name"), "razón social del cliente del exterior", 150),
    }
    eligibility = snapshot.get("export_eligibility")
    if (
        not isinstance(eligibility, dict)
        or eligibility.get("exporter_kind") not in {"national_exporter", "free_zone_business"}
        or not isinstance(eligibility.get("authority_reference"), str)
        or not eligibility["authority_reference"].strip()
    ):
        _invoice_error(
            "export_eligibility_invalid",
            "Falta la clasificación de exportador de la Factura de Exportación (E46)",
            "Elige la clasificación de exportador y escribe su referencia en la factura e inténtalo otra vez.",
        )
    request_eligibility = {
        "exporterKind": eligibility["exporter_kind"],
        "authorityReference": eligibility["authority_reference"].strip(),
    }

    items = []
    for line in sale["lines"]:
        if line["billing_indicator"] != "3":
            _invoice_error(
                "export_tax_invalid",
                "Las líneas de la Factura de Exportación (E46) deben llevar ITBIS tasa cero",
                "Usa un impuesto de tasa cero en cada línea.",
            )
        items.append(_invoice_line_item(line, rate))
    if not items:
        _invoice_error("empty_invoice", "La Factura de Exportación necesita al menos una línea", "Añade una línea.")

    payment_type = sale["payment_type"]
    if payment_type == "1":
        terms = {"type": "immediate"}
        allocations = []
        for allocation in sale.get("payment_allocations", []):
            method = INVOICE_PAYMENT_METHODS.get(allocation["method"])
            if method is None:
                _invoice_error(
                    "payment_method_invalid",
                    "La forma de pago no se admite en la factura",
                    "Revisa las formas de pago e inténtalo otra vez.",
                )
            allocations.append(
                {"method": method, "amount": format(_invoice_amount_in_dop(allocation["amount"], rate), ".2f")}
            )
        if allocations:
            terms["allocations"] = allocations
    elif payment_type == "2":
        terms = {"type": "credit", "dueOn": _invoice_date(snapshot.get("payment_due"), "fecha de vencimiento del pago")}
    else:
        terms = {"type": "free"}

    request = {
        "invoiceReference": source_id,
        "type": "E46",
        "source": {"id": source_id, "version": source_version},
        "currency": "DOP",
        "incomeType": _text(sale.get("income_type") or "01", "tipo de ingreso", 2),
        "paymentTerms": terms,
        "buyer": request_buyer,
        "eligibility": request_eligibility,
        "items": items,
        "pdfLayout": "a4",
        "expectedTotals": _invoice_expected_totals(snapshot, rate),
    }
    if foreign:
        request["foreignCurrency"] = foreign
    return request


def _invoice_currency(snapshot: dict) -> tuple[Decimal, dict | None]:
    _, foreign = _currency(snapshot)
    if foreign is None:
        return Decimal("1"), None
    return Decimal(foreign["exchange_rate"]), {
        "currencyCode": foreign["currency_code"],
        "exchangeRate": foreign["exchange_rate"],
    }


def _invoice_amount_in_dop(value, rate: Decimal) -> Decimal:
    return _money(_snapshot_money(value) * rate)


def _invoice_unit_price_in_dop(value, rate: Decimal, field: str) -> str:
    amount = Decimal(_decimal(value, 4, field)) * rate
    return format(amount.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP), ".4f")


def _invoice_expected_totals(snapshot: dict, rate: Decimal) -> dict[str, str]:
    return {
        "net": format(_invoice_amount_in_dop(snapshot.get("amount_untaxed"), rate), ".2f"),
        "tax": format(_invoice_amount_in_dop(snapshot.get("amount_tax"), rate), ".2f"),
        "total": format(_invoice_amount_in_dop(snapshot.get("amount_total"), rate), ".2f"),
        "nonBillable": "0.00",
    }


def _invoice_item_unit(line: dict) -> str:
    unit = INVOICE_UNITS.get(str(line["measurement_unit"]))
    if unit is None:
        _invoice_error(
            "invoice_unit_unsupported",
            f"La unidad de medida «{line['measurement_unit']}» todavía no se puede emitir como factura",
            "Configura una unidad equivalente a unidad, kilogramo, litro, metro o pieza.",
        )
    return unit


def _invoice_line_item(line: dict, rate: Decimal) -> dict:
    identifier = line["source_line_id"]
    item = {
        "id": identifier,
        "description": line["name"],
        "quantity": line["quantity"],
        "unit": _invoice_item_unit(line),
        "kind": "service" if line["goods_or_service_indicator"] == "2" else "good",
        "unitPrice": _invoice_unit_price_in_dop(line["unit_price"], rate, f"precio de la línea {identifier}"),
    }
    if line.get("item_codes"):
        item["itemCodes"] = [{"typeCode": code["type_code"], "code": code["code"]} for code in line["item_codes"]]
    return item


def _invoice_minor_expense_request(snapshot: dict) -> dict:
    source_id = _text(snapshot.get("source_id"), "referencia de la factura", 128)
    source_version = _text(snapshot.get("source_version"), "versión de la factura", 128)
    minor_expense = _minor_expense_snapshot(snapshot)
    if minor_expense.get("payment_type") == "2":
        _invoice_error(
            "invoice_payment_terms_unsupported",
            "El tipo E43 no admite términos de pago a crédito en la factura canónica",
            "Quita el plazo de crédito del Comprobante para Gastos Menores (E43).",
        )
    rate, foreign = _invoice_currency(snapshot)
    request = {
        "invoiceReference": source_id,
        "type": "E43",
        "source": {"id": source_id, "version": source_version},
        "currency": "DOP",
        "items": [_invoice_line_item(line, rate) for line in minor_expense["lines"]],
        "pdfLayout": "receipt80mm",
        "expectedTotals": _invoice_expected_totals(snapshot, rate),
    }
    if minor_expense.get("payment_type") == "1":
        request["paymentTerms"] = {"type": "immediate"}
    elif minor_expense.get("payment_type") == "3":
        request["paymentTerms"] = {"type": "free"}
    if foreign:
        request["foreignCurrency"] = foreign
    return request


def _invoice_foreign_payment_request(snapshot: dict) -> dict:
    source_id = _text(snapshot.get("source_id"), "referencia de la factura", 128)
    source_version = _text(snapshot.get("source_version"), "versión de la factura", 128)
    foreign_payment = _foreign_payment_snapshot(snapshot)
    rate, foreign = _invoice_currency(snapshot)
    withheld_weights = [Decimal(line["income_tax_withheld"]) for line in foreign_payment["lines"]]
    withholding_total = _money(sum(withheld_weights, Decimal("0")) * rate)
    withheld_shares = allocate_cumulatively(withholding_total, withheld_weights)
    items = []
    for line, withheld in zip(foreign_payment["lines"], withheld_shares, strict=True):
        item = _invoice_line_item(line, rate)
        item["incomeTaxWithheld"] = format(withheld, ".2f")
        items.append(item)

    request = {
        "invoiceReference": source_id,
        "type": "E47",
        "source": {"id": source_id, "version": source_version},
        "currency": "DOP",
        "foreignPayee": {
            "foreignId": foreign_payment["foreign_payee"]["foreign_identifier"],
            "legalName": foreign_payment["foreign_payee"]["legal_name"],
        },
        "withholdingBasis": {
            "basisKind": "dominican_source_income",
            "authorityReference": foreign_payment["withholding_basis"]["authority_reference"],
        },
        "items": items,
        "pdfLayout": "a4",
        "expectedTotals": _invoice_expected_totals(snapshot, rate),
    }
    payment_type = foreign_payment.get("payment_type")
    allocations = foreign_payment.get("payment_allocations", [])
    if payment_type == "1" or (payment_type is None and allocations):
        terms = {"type": "immediate"}
        if allocations:
            terms["allocations"] = [
                {
                    "method": INVOICE_PAYMENT_METHODS[allocation["method"]],
                    "amount": format(_invoice_amount_in_dop(allocation["amount"], rate), ".2f"),
                }
                for allocation in allocations
            ]
        request["paymentTerms"] = terms
    elif payment_type == "2":
        request["paymentTerms"] = {
            "type": "credit",
            "dueOn": _date(snapshot.get("payment_due"), "fecha de vencimiento del pago"),
        }
    elif payment_type == "3":
        request["paymentTerms"] = {"type": "free"}
    if foreign:
        request["foreignCurrency"] = foreign
    return request


def _money(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _snapshot_money(value) -> Decimal:
    """Read an Odoo float amount at cent precision, discarding binary float noise."""
    return _money(abs(Decimal(str(value or 0))))


def allocate_cumulatively(total: Decimal, weights: list) -> list[Decimal]:
    """Split a cent total across weights so each running sum rounds once, like Timbro's line ITBIS."""
    weights = [Decimal(str(weight)) for weight in weights]
    weight_total = sum(weights, Decimal("0"))
    allocated = Decimal("0")
    cumulative = Decimal("0")
    result = []
    for weight in weights:
        cumulative += weight
        target = _money(total * cumulative / weight_total) if weight_total else Decimal("0")
        result.append(target - allocated)
        allocated = target
    return result


def _fiscal_totals(lines: list[dict], *, tax_inclusive: bool) -> tuple[Decimal, Decimal] | None:
    """Return the tax and total Timbro calculates, or None when tax-inclusive ITBIS cannot reconcile.

    Timbro sums each line's rounded amount per ITBIS rate and per additional-tax
    code and rounds each bucket's tax once; non-billable lines stay outside. With
    tax-inclusive amounts an ITBIS bucket's base is its gross divided by 1 + rate,
    and the bucket is refused unless base plus rounded tax equals that gross.
    """
    billable = Decimal("0")
    itbis_amounts: dict[str, Decimal] = {}
    additional_bases: dict[str, Decimal] = {}
    for line in lines:
        amount = _money(Decimal(line["quantity"]) * Decimal(line["unit_price"]))
        indicator = line["billing_indicator"]
        if indicator == "0":
            continue
        if indicator in ITBIS_RATES:
            itbis_amounts[indicator] = itbis_amounts.get(indicator, Decimal("0")) + amount
        else:
            billable += amount
        for code in line.get("additional_tax_codes", []):
            divided = tax_inclusive and (code == "001" or (code != "005" and indicator == "1"))
            additional_bases[code] = additional_bases.get(code, Decimal("0")) + (
                amount / Decimal("1.18") if divided else amount
            )
    tax = Decimal("0")
    for indicator, amount in itbis_amounts.items():
        rate = ITBIS_RATES[indicator]
        base = _money(amount / (1 + rate)) if tax_inclusive else amount
        itbis = _money(base * rate)
        if tax_inclusive and base + itbis != amount:
            return None
        billable += base
        tax += itbis
    for code, base in additional_bases.items():
        tax += _money(base * ADDITIONAL_TAX_RATES[code])
    return tax, billable + tax


def _tax_inclusive_body(snapshot: dict, body: dict, document_type: str) -> dict | None:
    """Project gross prices when every ITBIS line of the document has its ITBIS included in the price."""
    if document_type not in TAX_INCLUSIVE_DOCUMENT_TYPES or body.get("discounts_or_surcharges"):
        return None
    source_lines = snapshot.get("lines", [])
    itbis_lines = [line for line in source_lines if line.get("tax_treatment") in {"itbis_18", "itbis_16"}]
    if not itbis_lines or any(line.get("gross_unit_price") is None for line in itbis_lines):
        return None
    lines = []
    for source, line in zip(source_lines, body["lines"], strict=True):
        if source.get("gross_unit_price") is not None:
            line = {
                **line,
                "unit_price": _decimal(
                    source["gross_unit_price"],
                    4,
                    f"precio de la línea {line['source_line_id']}",
                    absolute=document_type in {"33", "34"},
                ),
            }
        lines.append(line)
    return {**body, "tax_inclusive_amounts": "1", "lines": lines}


def _reconciled_body(snapshot: dict, body: dict, document_type: str, *, reconcile_totals: bool) -> dict:
    """Choose the representation whose Timbro totals equal Odoo's, preferring tax-inclusive gross prices."""
    inclusive = _tax_inclusive_body(snapshot, body, document_type)
    candidates = [inclusive, body] if inclusive else [body]
    if not reconcile_totals:
        return candidates[0]
    expected = (_snapshot_money(snapshot.get("amount_tax")), _snapshot_money(snapshot.get("amount_total")))
    for candidate in candidates:
        if _fiscal_totals(candidate["lines"], tax_inclusive="tax_inclusive_amounts" in candidate) == expected:
            allocations = candidate.get("payment_allocations") or []
            if allocations and sum(Decimal(allocation["amount"]) for allocation in allocations) != expected[1]:
                raise MappingError(
                    "payment_allocation_total_mismatch",
                    f"Los pagos no suman el total del comprobante ({expected[1]})",
                    "Corrige los pagos de la factura e inténtalo otra vez.",
                )
            return candidate
    tax, total = _fiscal_totals(body["lines"], tax_inclusive=False)
    raise MappingError(
        "fiscal_totals_mismatch",
        f"Con estos precios el comprobante tendría impuestos de {tax} y un total de {total}, "
        f"pero la factura tiene impuestos de {expected[0]} y un total de {expected[1]}",
        "Cambia el precio o la cantidad de una línea con ITBIS incluido para que el ITBIS cuadre al centavo, "
        "e inténtalo otra vez.",
    )


def check_fiscal_totals(snapshot: dict) -> None:
    """Raise ``fiscal_totals_mismatch`` unless Timbro reproduces the snapshot's tax and total from its lines."""
    document_type = _document_type(snapshot)
    body = {"lines": [_line(line, document_type=document_type) for line in snapshot.get("lines", [])]}
    _reconciled_body(snapshot, body, document_type, reconcile_totals=True)


def _action(snapshot: dict, document_type: str) -> dict:
    if document_type not in {"33", "34"}:
        return {"kind": "issue"}
    affected = snapshot.get("affected_operation_id")
    if not affected or not UUID_RE.fullmatch(str(affected)):
        raise MappingError(
            "affected_operation_missing",
            "La nota necesita la factura original aceptada por Timbro",
            "Relaciona la nota con la factura original e inténtalo otra vez.",
        )
    original_id = snapshot.get("original_source_id")
    original_version = snapshot.get("original_source_version")
    if not original_id or original_version is None:
        raise MappingError(
            "original_source_missing",
            "La nota no tiene la referencia de la factura original",
            "Crea la nota desde la factura original e inténtalo otra vez.",
        )
    correction = str(
        snapshot.get("adjustment_correction") or ("cancel" if document_type == "34" else "correct_amounts")
    )
    allowed = {"33": {"correct_text", "correct_amounts"}, "34": {"cancel", "correct_text", "correct_amounts"}}[
        document_type
    ]
    if correction not in allowed:
        raise MappingError(
            "adjustment_correction_invalid",
            "Ese tipo de corrección no se admite en este comprobante",
            "Elige otro tipo de corrección e inténtalo otra vez.",
        )
    return {
        "kind": "debit_note" if document_type == "33" else "credit_note",
        "correction": correction,
        "affected_fiscal_operation_id": str(affected),
        "original_source": {"id": str(original_id), "version": str(original_version)},
        "reason": _text(snapshot.get("adjustment_reason"), "motivo de la corrección", 90),
    }


def build_issue_request(snapshot: dict, *, numbering_mode: str = "central", reconcile_totals: bool = True) -> dict:
    """Build a canonical Invoice request for every supported e-CF type.

    ``reconcile_totals=False`` builds the body of a document that Odoo holds for
    review instead of refusing it, for sales the customer has already paid.
    """
    if numbering_mode not in {"central", "external"}:
        raise MappingError(
            "invalid_numbering_mode",
            "La numeración elegida no es válida",
            "Elige si Timbro asigna los números o usas tu propia numeración.",
        )
    document_type = _document_type(snapshot)
    if document_type in {"31", "32"}:
        request = _invoice_request(snapshot, document_type)
    elif document_type in {"33", "34"}:
        request = _invoice_note_request({**snapshot, "numbering_mode": numbering_mode}, document_type)
    elif document_type == "41":
        request = _invoice_purchase_request(snapshot)
    elif document_type == "44":
        request = _invoice_special_regime_request(snapshot)
    elif document_type == "45":
        request = _invoice_government_request(snapshot)
    elif document_type == "46":
        request = _invoice_export_request(snapshot)
    elif document_type == "43":
        request = _invoice_minor_expense_request(snapshot)
    else:
        request = _invoice_foreign_payment_request(snapshot)

    if numbering_mode == "external":
        number = str(snapshot.get("external_fiscal_number") or "")
        if not re.fullmatch(rf"E{document_type}[0-9]{{10}}", number):
            raise MappingError(
                "external_number_invalid",
                "El e-NCF no tiene el formato correcto",
                f"Escribe E{document_type} seguido de diez dígitos.",
            )
        expiry = snapshot.get("sequence_expires_on")
        if document_type in EXPIRY_REQUIRED_DOCUMENT_TYPES and not expiry:
            raise MappingError(
                "sequence_expiry_missing",
                f"Falta la fecha de vencimiento de tu rango para el tipo E{document_type}",
                "Escríbela en la factura e inténtalo otra vez.",
            )
        if document_type in EXPIRY_FORBIDDEN_DOCUMENT_TYPES and expiry:
            raise MappingError(
                "sequence_expiry_forbidden",
                f"El tipo E{document_type} no lleva fecha de vencimiento del rango",
                "Quita la fecha e inténtalo otra vez.",
            )
        numbering = {"eNcf": number}
        if expiry:
            numbering["sequenceExpiresOn"] = _invoice_date(expiry, "fecha de vencimiento del rango")
        request["numbering"] = numbering
    return request


def request_source_coordinate(request: dict) -> tuple[str, str]:
    source = request["source"]
    return source["id"], str(source["version"])

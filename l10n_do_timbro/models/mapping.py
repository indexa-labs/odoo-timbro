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


def _dgii_location_code(value, field: str) -> str:
    code = str(value or "")
    if not code:
        raise MappingError(
            "supplier_location_code_missing",
            f"Falta el código DGII de «{field}» del proveedor",
            "Completa en el contacto del proveedor el municipio y la provincia según la Tabla III de la DGII.",
        )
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
        province_code == "000000"
        or province_code[2:] != "0000"
        or municipality_code[:2] != province_code[:2]
        or municipality_code == province_code
    ):
        raise MappingError(
            "supplier_location_codes_mismatch",
            "Los códigos de municipio y provincia del proveedor no corresponden entre sí",
            "Elige de la Tabla III de la DGII un municipio que pertenezca a la provincia indicada.",
        )
    result["supplier"] = {
        "identity_number": _tax_id(supplier.get("identity_number"), "RNC o cédula del proveedor"),
        "legal_name": _text(supplier.get("legal_name"), "razón social del proveedor", 150),
        "contact_name": _text(supplier.get("contact_name"), "contacto del proveedor", 80),
        "email": _text(supplier.get("email"), "correo del proveedor", 80),
        "address": _text(supplier.get("address"), "dirección del proveedor", 100),
        "municipality_code": municipality_code,
        "province_code": province_code,
        "internal_code": _text(supplier.get("internal_code"), "código interno del proveedor", 20),
    }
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
    if snapshot.get("payment_type") is not None:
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
    if snapshot.get("payment_type") is not None:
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
    """Build one task-oriented Source ``POST /v1/fiscal-operations`` body.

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
    source_id = _text(snapshot.get("source_id"), "referencia de la factura", 128)
    source_version = _text(snapshot.get("source_version"), "versión de la factura", 128)
    numbering = {"kind": "central_assignment"}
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
        numbering = {"kind": "external_assignment", "fiscal_number": number}
        if expiry:
            numbering["sequence_expires_on"] = _date(expiry, "fecha de vencimiento del rango")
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
    snapshot_body = _reconciled_body(snapshot, snapshot_body, document_type, reconcile_totals=reconcile_totals)
    return {
        "id": source_id,
        "version": source_version,
        "printed_representation_profile": snapshot.get("printed_representation_profile")
        or ("receipt_80mm" if document_type in {"31", "32", "41", "43"} else "a4"),
        "numbering_instruction": numbering,
        "action": _action(snapshot, document_type),
        "document": {"kind": f"type{document_type}", "snapshot": snapshot_body},
    }

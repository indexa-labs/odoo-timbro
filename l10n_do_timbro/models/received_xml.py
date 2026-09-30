# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Parse the source-owned facts of a signed Dominican e-CF.

Timbro remains the authority for reception, signature verification, and DGII
protocol state.  This parser only projects the already-retained XML into Odoo
fields so a merchant can review it and prepare an accounting document.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

MAX_XML_BYTES = 10 * 1024 * 1024
DOCUMENT_TYPES = {"31", "32", "33", "34", "41", "43", "44", "45", "46", "47"}
ADDITIONAL_TAX_CODES = {f"{code:03d}" for code in range(1, 40)}
LEGAL_TIP_CODE = "001"
LEGAL_TIP_RATE = Decimal("10")
ENCF_PATTERN = re.compile(r"^E(31|32|33|34|41|43|44|45|46|47)[0-9]{10}$")
DECIMAL_TOLERANCE = Decimal("0.01")


class ReceivedXmlError(ValueError):
    """The retained XML cannot be projected safely into an Odoo inbox row."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _local_name(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _descendant(node: ElementTree.Element | None, name: str) -> ElementTree.Element | None:
    if node is None:
        return None
    return next((child for child in node.iter() if _local_name(child.tag) == name), None)


def _descendants(node: ElementTree.Element | None, name: str) -> list[ElementTree.Element]:
    if node is None:
        return []
    return [child for child in node.iter() if _local_name(child.tag) == name]


def _text(node: ElementTree.Element | None, name: str, *, required: bool = False) -> str:
    child = _descendant(node, name)
    value = (child.text or "").strip() if child is not None else ""
    if required and not value:
        raise ReceivedXmlError("required_xml_fact_missing", f"Al comprobante firmado le falta {name}")
    return value


def _decimal(node: ElementTree.Element | None, name: str, *, required: bool = False) -> str:
    value = _text(node, name, required=required)
    if not value:
        return "0"
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ReceivedXmlError(
            "invalid_xml_decimal", f"El comprobante firmado tiene un valor no válido en {name}"
        ) from exc
    if not number.is_finite():
        raise ReceivedXmlError("invalid_xml_decimal", f"El comprobante firmado tiene un valor no válido en {name}")
    if number < 0:
        raise ReceivedXmlError("invalid_xml_decimal", f"El comprobante firmado tiene un valor negativo en {name}")
    return format(number, "f")


def _date(value: str, name: str) -> str | None:
    if not value:
        return None
    for pattern in ("%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            continue
    raise ReceivedXmlError("invalid_xml_date", f"El comprobante firmado tiene un valor no válido en {name}")


def _datetime(value: str, name: str) -> str | None:
    if not value:
        return None
    normalized = value.removesuffix("Z")
    for pattern in (
        "%d-%m-%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%S.%f",
    ):
        try:
            return datetime.strptime(normalized, pattern).isoformat(sep=" ")
        except ValueError:
            continue
    raise ReceivedXmlError("invalid_xml_datetime", f"El comprobante firmado tiene un valor no válido en {name}")


def _parse_item_codes(item: ElementTree.Element) -> list[dict[str, str]]:
    tables = [child for child in item if _local_name(child.tag) == "TablaCodigosItem"]
    if not tables:
        return []
    if len(tables) != 1:
        raise ReceivedXmlError("item_codes_invalid", "The signed e-CF item-code table is invalid.")
    table = tables[0]
    entries = list(table)
    if not 1 <= len(entries) <= 5 or any(_local_name(entry.tag) != "CodigosItem" for entry in entries):
        raise ReceivedXmlError("item_codes_invalid", "The signed e-CF item-code table is invalid.")
    item_codes = []
    for entry in entries:
        fields = list(entry)
        if (
            len(fields) != 2
            or [_local_name(field.tag) for field in fields] != ["TipoCodigo", "CodigoItem"]
            or any(list(field) for field in fields)
        ):
            raise ReceivedXmlError("item_codes_invalid", "The signed e-CF item-code table is invalid.")
        type_code = fields[0].text or ""
        code = fields[1].text or ""
        if (
            not type_code.strip()
            or len(type_code) > 14
            or not _xml_10_text(type_code)
            or not code.strip()
            or len(code) > 35
            or not _xml_10_text(code)
        ):
            raise ReceivedXmlError("item_codes_invalid", "The signed e-CF item-code table is invalid.")
        item_codes.append({"type_code": type_code, "code": code})
    return item_codes


def _xml_10_text(value: str) -> bool:
    return all(
        ord(character) in (0x09, 0x0A, 0x0D)
        or 0x20 <= ord(character) <= 0xD7FF
        or 0xE000 <= ord(character) <= 0xFFFD
        or 0x10000 <= ord(character) <= 0x10FFFF
        for character in value
    )


def _parse_line(item: ElementTree.Element, fallback_number: int, *, foreign_currency: bool) -> dict:
    number_text = _text(item, "NumeroLinea") or str(fallback_number)
    if not number_text.isdigit() or int(number_text) < 1:
        raise ReceivedXmlError("invalid_line_number", "El comprobante firmado tiene un valor no válido en NumeroLinea")
    quantity = _decimal(item, "CantidadItem", required=True)
    if Decimal(quantity) <= 0:
        raise ReceivedXmlError(
            "invalid_line_quantity", "El comprobante firmado tiene una CantidadItem que no es mayor que cero"
        )
    name = _text(item, "NombreItem", required=True)
    billing_indicator = _text(item, "IndicadorFacturacion", required=True)
    if billing_indicator not in {"1", "2", "3", "4", "5"}:
        raise ReceivedXmlError(
            "billing_indicator_invalid", "El comprobante firmado tiene un valor no válido en IndicadorFacturacion"
        )
    good_or_service = _text(item, "IndicadorBienoServicio")
    if good_or_service not in {"", "1", "2"}:
        raise ReceivedXmlError(
            "good_or_service_invalid", "El comprobante firmado tiene un valor no válido en IndicadorBienoServicio"
        )
    other = _descendant(item, "OtraMonedaDetalle")
    if foreign_currency and other is None:
        raise ReceivedXmlError(
            "foreign_currency_line_missing",
            "A una línea del comprobante en otra moneda le falta OtraMonedaDetalle",
        )
    unit_price_dop = _decimal(item, "PrecioUnitarioItem", required=True)
    discount_dop = _decimal(item, "DescuentoMonto")
    surcharge_dop = _decimal(item, "RecargoMonto")
    amount_dop = _decimal(item, "MontoItem", required=True)
    item_codes = _parse_item_codes(item)
    additional_tax_codes = [
        _text(tax, "TipoImpuesto", required=True)
        for tax in _descendants(_descendant(item, "TablaImpuestoAdicional"), "ImpuestoAdicional")
    ]
    if any(code not in ADDITIONAL_TAX_CODES for code in additional_tax_codes):
        raise ReceivedXmlError(
            "additional_tax_code_invalid", "El comprobante firmado tiene un código de impuesto adicional no válido"
        )
    return {
        "line_number": int(number_text),
        "item_code": item_codes[0]["code"] if len(item_codes) == 1 else "",
        "item_codes": item_codes,
        "item_name": name[:150],
        "description": _text(item, "DescripcionItem")[:1000],
        "quantity": quantity,
        "measurement_unit": _text(item, "UnidadMedida")[:2],
        "unit_price": _decimal(other, "PrecioOtraMoneda", required=True) if foreign_currency else unit_price_dop,
        "discount": _decimal(other, "DescuentoOtraMoneda") if foreign_currency else discount_dop,
        "surcharge": _decimal(other, "RecargoOtraMoneda") if foreign_currency else surcharge_dop,
        "billing_indicator": billing_indicator,
        "good_or_service": good_or_service,
        "amount": _decimal(other, "MontoItemOtraMoneda", required=True) if foreign_currency else amount_dop,
        "unit_price_dop": unit_price_dop,
        "discount_dop": discount_dop,
        "surcharge_dop": surcharge_dop,
        "amount_dop": amount_dop,
        "additional_tax_codes": additional_tax_codes,
        "itbis_withheld": _decimal(_descendant(item, "Retencion"), "MontoITBISRetenido"),
        "isr_withheld": _decimal(_descendant(item, "Retencion"), "MontoISRRetenido"),
    }


def _parse_additional_taxes(node: ElementTree.Element | None, *, foreign_currency: bool) -> list[dict]:
    parent_name = "ImpuestosAdicionalesOtraMoneda" if foreign_currency else "ImpuestosAdicionales"
    detail_name = "ImpuestoAdicionalOtraMoneda" if foreign_currency else "ImpuestoAdicional"
    suffix = "OtraMoneda" if foreign_currency else ""
    parent = _descendant(node, parent_name)
    details = []
    for tax in _descendants(parent, detail_name):
        code = _text(tax, f"TipoImpuesto{suffix}", required=True)
        if code not in ADDITIONAL_TAX_CODES:
            raise ReceivedXmlError(
                "additional_tax_code_invalid", "El comprobante firmado tiene un código de impuesto adicional no válido"
            )
        rate = _decimal(tax, f"TasaImpuestoAdicional{suffix}", required=True)
        amount_fields = (
            f"MontoImpuestoSelectivoConsumoEspecifico{suffix}",
            f"MontoImpuestoSelectivoConsumoAdvalorem{suffix}",
            f"OtrosImpuestosAdicionales{suffix}",
        )
        amounts = {name: _decimal(tax, name) for name in amount_fields}
        amount = format(sum((Decimal(value) for value in amounts.values()), Decimal("0")), "f")
        details.append(
            {
                "code": code,
                "rate": rate,
                "amount": amount,
                "legal_tip_amount": amounts[f"OtrosImpuestosAdicionales{suffix}"] if code == LEGAL_TIP_CODE else "0",
                **amounts,
            }
        )
    legal_tips = [detail for detail in details if detail["code"] == LEGAL_TIP_CODE]
    if len(legal_tips) > 1:
        raise ReceivedXmlError("legal_tip_ambiguous", "El comprobante firmado tiene más de una propina legal")
    if legal_tips:
        legal_tip = legal_tips[0]
        if Decimal(legal_tip["rate"]) != LEGAL_TIP_RATE:
            raise ReceivedXmlError(
                "legal_tip_rate_invalid", "El comprobante firmado tiene una propina legal distinta del 10 %"
            )
        if any(
            Decimal(legal_tip[name])
            for name in (
                f"MontoImpuestoSelectivoConsumoEspecifico{suffix}",
                f"MontoImpuestoSelectivoConsumoAdvalorem{suffix}",
            )
        ):
            raise ReceivedXmlError(
                "legal_tip_components_invalid",
                "La propina legal del comprobante firmado debe ir en OtrosImpuestosAdicionales",
            )
        if Decimal(legal_tip["legal_tip_amount"]) <= 0:
            raise ReceivedXmlError(
                "legal_tip_amount_missing", "La propina legal del comprobante firmado no tiene monto"
            )
    return details


def _assert_close(actual: Decimal, expected: Decimal, code: str, message: str) -> None:
    if abs(actual - expected) > DECIMAL_TOLERANCE:
        raise ReceivedXmlError(code, message)


def _validate_projection(lines: list[dict], totals: dict, dop_totals: dict, exchange_rate: str) -> None:
    billable = sum(
        (Decimal(line["amount"]) for line in lines if line["billing_indicator"] != "5"),
        Decimal("0"),
    )
    declared_base = Decimal(totals["taxable_amount"]) + Decimal(totals["exempt_amount"])
    _assert_close(
        billable,
        declared_base,
        "received_document_line_total_mismatch",
        "Las líneas facturables no suman los totales gravado y exento firmados",
    )
    additional_total = Decimal(totals["generic_additional_tax_amount"]) + Decimal(totals["legal_tip_amount"])
    _assert_close(
        additional_total,
        Decimal(totals["additional_tax_amount"]),
        "received_document_additional_tax_mismatch",
        "El detalle de impuestos adicionales no suma MontoImpuestoAdicional",
    )
    declared_total = declared_base + Decimal(totals["itbis_amount"]) + additional_total
    _assert_close(
        Decimal(totals["total_amount"]),
        declared_total,
        "received_document_total_mismatch",
        "El total firmado no coincide con la suma de sus componentes fiscales",
    )
    rate = Decimal(exchange_rate)
    if rate == 1 and totals is dop_totals:
        return
    for field_name in (
        "taxable_amount",
        "exempt_amount",
        "itbis_amount",
        "additional_tax_amount",
        "generic_additional_tax_amount",
        "legal_tip_amount",
        "total_amount",
    ):
        _assert_close(
            Decimal(totals[field_name]) * rate,
            Decimal(dop_totals[field_name]),
            "received_document_exchange_mismatch",
            "Los totales en otra moneda no coinciden con sus equivalentes firmados en pesos",
        )
    for line in lines:
        _assert_close(
            Decimal(line["amount"]) * rate,
            Decimal(line["amount_dop"]),
            "received_document_exchange_mismatch",
            "Una línea en otra moneda no coincide con su equivalente firmado en pesos",
        )


def parse_received_ecf(content: bytes) -> dict:
    """Return a strict, JSON-serializable projection of one signed e-CF."""

    if not content or len(content) > MAX_XML_BYTES:
        raise ReceivedXmlError("xml_size_invalid", "El comprobante firmado está vacío o pesa más de 10 MB")
    probe = content.upper()
    if b"<!DOCTYPE" in probe or b"<!ENTITY" in probe:
        raise ReceivedXmlError(
            "xml_declaration_forbidden",
            "El comprobante firmado contiene un DTD o una entidad XML no permitida (forbidden)",
        )
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise ReceivedXmlError("xml_malformed", "El comprobante firmado no es un XML válido") from exc

    document_type = _text(root, "TipoeCF", required=True)
    fiscal_number = _text(root, "eNCF", required=True)
    match = ENCF_PATTERN.fullmatch(fiscal_number)
    if document_type not in DOCUMENT_TYPES or not match or match.group(1) != document_type:
        raise ReceivedXmlError(
            "document_identity_invalid",
            "El tipo del comprobante firmado no coincide con el prefijo de su e-NCF",
        )

    issuer = _descendant(root, "Emisor")
    buyer = _descendant(root, "Comprador")
    totals = _descendant(root, "Totales")
    other_currency = _descendant(root, "OtraMoneda")
    items_parent = _descendant(root, "DetallesItems")
    items = _descendants(items_parent, "Item")
    if not items:
        raise ReceivedXmlError("document_lines_missing", "El comprobante firmado no tiene líneas (Item)")

    currency = (_text(other_currency, "TipoMoneda") if other_currency is not None else "") or "DOP"
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ReceivedXmlError("currency_invalid", "El comprobante firmado tiene un valor no válido en TipoMoneda")
    foreign_currency = currency != "DOP"
    exchange_rate = (
        _decimal(other_currency, "TipoCambio", required=foreign_currency) if other_currency is not None else "1"
    )
    if Decimal(exchange_rate) <= 0:
        raise ReceivedXmlError(
            "exchange_rate_invalid", "El comprobante firmado tiene un TipoCambio que no es mayor que cero"
        )
    dop_totals = {
        "taxable_amount": _decimal(totals, "MontoGravadoTotal"),
        "exempt_amount": _decimal(totals, "MontoExento"),
        "itbis_amount": _decimal(totals, "TotalITBIS"),
        "additional_tax_amount": _decimal(totals, "MontoImpuestoAdicional"),
        "total_amount": _decimal(totals, "MontoTotal", required=True),
    }
    dop_additional_taxes = _parse_additional_taxes(totals, foreign_currency=False)
    dop_legal_tip = next(
        (Decimal(tax["legal_tip_amount"]) for tax in dop_additional_taxes if tax["code"] == LEGAL_TIP_CODE),
        Decimal("0"),
    )
    dop_totals["legal_tip_amount"] = format(dop_legal_tip, "f")
    dop_totals["generic_additional_tax_amount"] = format(
        Decimal(dop_totals["additional_tax_amount"]) - dop_legal_tip, "f"
    )
    if Decimal(dop_totals["generic_additional_tax_amount"]) < 0:
        raise ReceivedXmlError(
            "received_document_additional_tax_mismatch",
            "La propina legal firmada supera MontoImpuestoAdicional",
        )
    if foreign_currency:
        invoice_totals = {
            "taxable_amount": _decimal(other_currency, "MontoGravadoTotalOtraMoneda"),
            "exempt_amount": _decimal(other_currency, "MontoExentoOtraMoneda"),
            "itbis_amount": _decimal(other_currency, "TotalITBISOtraMoneda"),
            "additional_tax_amount": _decimal(other_currency, "MontoImpuestoAdicionalOtraMoneda"),
            "total_amount": _decimal(other_currency, "MontoTotalOtraMoneda", required=True),
        }
        invoice_additional_taxes = _parse_additional_taxes(other_currency, foreign_currency=True)
        invoice_legal_tip = next(
            (Decimal(tax["legal_tip_amount"]) for tax in invoice_additional_taxes if tax["code"] == LEGAL_TIP_CODE),
            Decimal("0"),
        )
        invoice_totals["legal_tip_amount"] = format(invoice_legal_tip, "f")
        invoice_totals["generic_additional_tax_amount"] = format(
            Decimal(invoice_totals["additional_tax_amount"]) - invoice_legal_tip, "f"
        )
        if Decimal(invoice_totals["generic_additional_tax_amount"]) < 0:
            raise ReceivedXmlError(
                "received_document_additional_tax_mismatch",
                "La propina legal firmada en otra moneda supera MontoImpuestoAdicionalOtraMoneda",
            )
    else:
        invoice_totals = dop_totals
        invoice_additional_taxes = dop_additional_taxes

    parsed_lines = [
        _parse_line(item, index, foreign_currency=foreign_currency) for index, item in enumerate(items, start=1)
    ]
    if len(parsed_lines) != len({line["line_number"] for line in parsed_lines}):
        raise ReceivedXmlError("duplicate_line_number", "El comprobante firmado repite un NumeroLinea")
    amount_indicator = _text(root, "IndicadorMontoGravado", required=True)
    if amount_indicator not in {"0", "1"}:
        raise ReceivedXmlError(
            "tax_inclusion_indicator_invalid",
            "El comprobante firmado tiene un valor no válido en IndicadorMontoGravado",
        )
    _validate_projection(parsed_lines, invoice_totals, dop_totals, exchange_rate)

    return {
        "document_type": document_type,
        "fiscal_number": fiscal_number,
        "issuer_tax_id": _text(issuer, "RNCEmisor", required=True),
        "issuer_name": _text(issuer, "RazonSocialEmisor")[:150],
        "buyer_tax_id": _text(buyer, "RNCComprador"),
        "buyer_name": _text(buyer, "RazonSocialComprador")[:150],
        "issued_on": _date(_text(issuer, "FechaEmision", required=True), "FechaEmision"),
        "signed_at": _datetime(_text(root, "FechaHoraFirma"), "FechaHoraFirma"),
        "currency": currency,
        "exchange_rate": exchange_rate,
        "tax_included": amount_indicator == "1",
        "purchase_order_number": _text(buyer, "NumeroOrdenCompra")[:20],
        "modified_fiscal_number": _text(root, "NCFModificado")[:13],
        "modification_code": _text(root, "CodigoModificacion")[:1],
        **invoice_totals,
        "additional_taxes": invoice_additional_taxes,
        "dop_totals": dop_totals,
        "itbis_withheld": _decimal(totals, "TotalITBISRetenido"),
        "isr_withheld": _decimal(totals, "TotalISRRetencion"),
        "lines": parsed_lines,
    }

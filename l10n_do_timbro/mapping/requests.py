# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Build the Timbro Invoice API request of each e-CF type from an Odoo snapshot.

Odoo owns commercial calculation; Timbro owns fiscal canonicalization.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from .errors import MappingError
from .totals import allocate_cumulatively
from .values import (
    PAYMENT_METHODS,
    TAX_KINDS,
    UUID_RE,
    decimal_text,
    document_type,
    exchange,
    fiscal_lines,
    iso_date,
    location_code,
    money,
    payment_allocations,
    payment_type,
    require_dop,
    snapshot_money,
    tax_id,
    text,
)

ONE = Decimal("1")
GOVERNMENT_KINDS = frozenset(
    {"central_government", "decentralized_or_autonomous", "social_security", "other_noncommercial_government"}
)


def build_issue_request(snapshot: dict) -> dict:
    """Build the Invoice request of the snapshot's e-CF type."""
    code = document_type(snapshot)
    if code in {"31", "32"}:
        return _sale_request(snapshot, code)
    if code in {"33", "34"}:
        return _note_request(snapshot, code)
    return {
        "41": _purchase_request,
        "43": _minor_expense_request,
        "44": _special_regime_request,
        "45": _government_request,
        "46": _export_request,
        "47": _foreign_payment_request,
    }[code](snapshot)


def request_source_coordinate(request: dict) -> tuple[str, str]:
    source = request["source"]
    return source["id"], str(source["version"])


def _header(snapshot: dict, code: str, *, layout: str) -> dict:
    source_id = text(snapshot.get("source_id"), "referencia de la factura", 128)
    return {
        "invoiceReference": source_id,
        "type": f"E{code}",
        "source": {"id": source_id, "version": text(snapshot.get("source_version"), "versión de la factura", 128)},
        "currency": "DOP",
        "pdfLayout": layout,
    }


def _income_type(snapshot: dict) -> str:
    return text(snapshot.get("income_type") or "01", "tipo de ingreso", 2)


def _expected_totals(snapshot: dict, rate: Decimal = ONE) -> dict[str, str]:
    return {
        key: format(money(snapshot_money(snapshot.get(field)) * rate), ".2f")
        for key, field in (
            ("net", "amount_untaxed"),
            ("tax", "amount_tax"),
            ("total", "amount_total"),
            ("nonBillable", "amount_non_billable"),
        )
    }


def _payment_terms(
    snapshot: dict, rate: Decimal = ONE, *, optional: bool = False, with_allocations: bool = True
) -> dict | None:
    """The terms of TipoPago: immediate with its payments, credit until a date, or free."""
    kind = payment_type(snapshot, optional=optional)
    allocations = payment_allocations(snapshot) if with_allocations else []
    if kind == "1" or (kind is None and allocations):
        terms = {"type": "immediate"}
        if allocations:
            terms["allocations"] = [
                {
                    "method": PAYMENT_METHODS[allocation["method"]],
                    "amount": format(money(allocation["amount"] * rate), ".2f"),
                }
                for allocation in allocations
            ]
        return terms
    if kind == "2":
        return {"type": "credit", "dueOn": iso_date(snapshot.get("payment_due"), "fecha de vencimiento del pago")}
    if kind == "3":
        return {"type": "free"}
    return None


def _item(line: dict, rate: Decimal = ONE, *, tax: str = "none") -> dict:
    """One request item; `tax` is "none", "kind", or "kind_and_inclusion" as the e-CF type declares it."""
    unit_price = (Decimal(line["unit_price"]) * rate).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    item = {
        "id": line["source_line_id"],
        "description": line["name"],
        "quantity": line["quantity"],
        "unit": line["unit"],
        "kind": line["kind"],
        "unitPrice": format(unit_price, ".4f"),
    }
    if line["item_codes"]:
        item["itemCodes"] = line["item_codes"]
    if tax != "none":
        kind = TAX_KINDS[line["billing_indicator"]]
        item["tax"] = {"kind": kind}
        if tax == "kind_and_inclusion" and kind in {"itbis_18", "itbis_16"}:
            item["tax"]["included"] = line["tax_included"]
    return item


def _taxed_items(snapshot: dict, code: str) -> list[dict]:
    """Items that declare their ITBIS and its inclusion, with the legal tip as their only additional tax."""
    items = []
    for line in fiscal_lines(snapshot, code):
        item = _item(line, tax="kind_and_inclusion")
        additional = list(dict.fromkeys(line.get("additional_tax_codes", [])))
        if additional:
            if additional != ["001"]:
                raise MappingError(
                    "additional_tax_unsupported",
                    f"El impuesto adicional de la línea {line['source_line_id']} no se admite en E{code}",
                    "Quita los impuestos adicionales distintos de la propina legal.",
                )
            item["legalTip"] = True
        items.append(item)
    return items


def _require_billing_indicator(line: dict, indicator: str, code: str, message: str, action: str) -> None:
    if line["billing_indicator"] != indicator:
        raise MappingError(code, message, action)


def _sale_buyer(snapshot: dict, code: str) -> dict | None:
    buyer = snapshot.get("buyer") or {}
    kind = buyer.get("identity_kind")
    supported = {"identity_kind", "tax_id", "legal_name"} | (
        {"email", "address"} if code == "31" else {"foreign_identifier"}
    )
    if any(value not in (None, False, "", []) for key, value in buyer.items() if key not in supported):
        raise MappingError(
            "invoice_buyer_field_unsupported",
            "La factura canónica todavía no admite todos los datos del cliente",
            "Quita los datos adicionales del cliente o espera a que Timbro los admita.",
        )
    if code == "31":
        if kind not in (None, "domestic"):
            raise MappingError(
                "invoice_buyer_unsupported",
                "La Factura de Crédito Fiscal (E31) necesita un cliente dominicano identificado",
                "Elige un cliente con RNC o cédula dominicana.",
            )
        result = {
            "taxId": tax_id(buyer.get("tax_id"), "RNC o cédula del cliente"),
            "legalName": text(buyer.get("legal_name"), "razón social del cliente", 150),
        }
        for key, maximum, label in (("email", 80, "correo del cliente"), ("address", 100, "dirección del cliente")):
            if buyer.get(key) not in (None, False, ""):
                result[key] = text(buyer[key], label, maximum)
        return result
    if kind == "domestic" or (kind is None and buyer.get("tax_id")):
        return {
            "kind": "domestic",
            "taxId": tax_id(buyer.get("tax_id"), "RNC o cédula del cliente"),
            "legalName": text(buyer.get("legal_name"), "razón social del cliente", 150),
        }
    if kind == "foreign":
        return {
            "kind": "foreign",
            "foreignId": text(buyer.get("foreign_identifier"), "identificación extranjera del cliente", 20),
            "legalName": text(buyer.get("legal_name"), "razón social del cliente", 150),
        }
    if kind in (None, "anonymous"):
        return None
    raise MappingError(
        "invoice_buyer_unsupported",
        "El tipo de identidad del cliente no se admite en la Factura de Consumo (E32)",
        "Usa un consumidor final, un cliente dominicano o un cliente extranjero.",
    )


def _sale_request(snapshot: dict, code: str) -> dict:
    """E31 and E32."""
    require_dop(snapshot)
    request = _header(snapshot, code, layout="receipt80mm" if code == "32" else "a4")
    request["incomeType"] = _income_type(snapshot)
    buyer = _sale_buyer(snapshot, code)
    if buyer:
        request["buyer"] = buyer
    request["paymentTerms"] = _payment_terms(snapshot)
    request["items"] = _taxed_items(snapshot, code)
    request["expectedTotals"] = _expected_totals(snapshot)
    return request


def _note_request(snapshot: dict, code: str) -> dict:
    """E33 and E34: a debit or credit note on an invoice Timbro accepted."""
    require_dop(snapshot, "notas")
    original_id = snapshot.get("affected_invoice_id")
    if not original_id or not UUID_RE.fullmatch(str(original_id)):
        raise MappingError(
            "affected_invoice_missing",
            "La nota necesita la factura original aceptada por Timbro",
            "Relaciona la nota con la factura original e inténtalo otra vez.",
        )
    correction = str(snapshot.get("adjustment_correction") or ("cancel" if code == "34" else "correct_amounts"))
    modification_code = {"cancel": "1", "correct_text": "2", "correct_amounts": "3"}.get(correction)
    if modification_code not in {"33": {"2", "3"}, "34": {"1", "2", "3"}}[code]:
        raise MappingError(
            "adjustment_correction_invalid",
            "Ese tipo de corrección no se admite en este comprobante",
            "Elige otro tipo de corrección e inténtalo otra vez.",
        )
    request = _header(snapshot, code, layout="a4")
    request.update(
        {
            "incomeType": _income_type(snapshot),
            "originalInvoiceId": str(original_id),
            "modificationCode": modification_code,
            "reason": text(snapshot.get("adjustment_reason"), "motivo de la corrección", 90),
            # A credit note carries no payment table.
            "paymentTerms": _payment_terms(snapshot, with_allocations=code != "34"),
            "items": _taxed_items(snapshot, code),
            "expectedTotals": _expected_totals(snapshot),
        }
    )
    return request


def _purchase_request(snapshot: dict) -> dict:
    """E41: a purchase from a supplier who does not issue e-CF, with the ITBIS and ISR the buyer withholds."""
    require_dop(snapshot)
    supplier = snapshot.get("supplier") or {}
    municipality = location_code(supplier.get("municipality_code"), "municipio")
    province = location_code(supplier.get("province_code"), "provincia")
    if (
        municipality
        and province
        and (
            province == "000000"
            or province[2:] != "0000"
            or municipality[:2] != province[:2]
            or municipality == province
        )
    ):
        raise MappingError(
            "supplier_location_codes_mismatch",
            "Los códigos de municipio y provincia del proveedor no corresponden entre sí",
            "Elige de la Tabla III de la DGII un municipio que pertenezca a la provincia indicada.",
        )
    request_supplier = {
        "taxId": tax_id(supplier.get("identity_number"), "RNC o cédula del proveedor"),
        "legalName": text(supplier.get("legal_name"), "razón social del proveedor", 150),
    }
    for key, target, maximum, label in (
        ("contact_name", "contactName", 80, "contacto del proveedor"),
        ("email", "email", 80, "correo del proveedor"),
        ("address", "address", 100, "dirección del proveedor"),
        ("internal_code", "internalCode", 20, "código interno del proveedor"),
    ):
        if supplier.get(key) not in (None, False, ""):
            request_supplier[target] = text(supplier[key], label, maximum)
    if municipality:
        request_supplier["municipalityCode"] = municipality
    if province:
        request_supplier["provinceCode"] = province

    items = []
    for entry, line in zip(snapshot.get("lines", []), fiscal_lines(snapshot, "41"), strict=True):
        item = _item(line, tax="kind")
        withholding = {}
        for key, target, label in (
            ("itbis_withheld", "itbisAmount", "ITBIS retenido"),
            ("income_tax_withheld", "incomeTaxAmount", "ISR retenido"),
        ):
            if entry.get(key) is None:
                continue
            amount = decimal_text(entry[key], 2, label)
            if target == "incomeTaxAmount" and Decimal(amount) > 0 and line["kind"] != "service":
                raise MappingError(
                    "income_tax_withholding_not_applicable",
                    "La retención de ISR del Comprobante de Compras (E41) solo aplica a servicios",
                    "Usa un producto de tipo servicio para retener ISR o corrige la retención de la línea.",
                )
            if Decimal(amount) != 0 or target == "itbisAmount":
                withholding[target] = amount
        if withholding:
            item["withholding"] = withholding
        items.append(item)

    request = _header(snapshot, "41", layout="receipt80mm")
    request.update(
        {
            "paymentTerms": _payment_terms(snapshot),
            "supplier": request_supplier,
            "items": items,
            "expectedTotals": _expected_totals(snapshot),
        }
    )
    return request


def _minor_expense_request(snapshot: dict) -> dict:
    """E43: minor expenses, all exempt, paid at once or free."""
    rate, foreign = exchange(snapshot)
    terms = _payment_terms(snapshot, rate, optional=True, with_allocations=False)
    if terms and terms["type"] == "credit":
        raise MappingError(
            "invoice_payment_terms_unsupported",
            "El tipo E43 no admite términos de pago a crédito en la factura canónica",
            "Quita el plazo de crédito del Comprobante para Gastos Menores (E43).",
        )
    items = []
    for line in fiscal_lines(snapshot, "43"):
        _require_billing_indicator(
            line,
            "4",
            "minor_expense_tax_invalid",
            "Las líneas del Comprobante para Gastos Menores (E43) deben ser exentas",
            "Usa un impuesto exento en cada línea.",
        )
        items.append(_item(line, rate))
    request = _header(snapshot, "43", layout="receipt80mm")
    request.update({"items": items, "expectedTotals": _expected_totals(snapshot, rate)})
    if terms:
        request["paymentTerms"] = terms
    if foreign:
        request["foreignCurrency"] = foreign
    return request


def _special_regime_request(snapshot: dict) -> dict:
    """E44: an exempt sale to a buyer under a special tax regime, or to a foreign diplomat."""
    rate, foreign = exchange(snapshot)
    buyer = snapshot.get("buyer") or {}
    buyer_kind = buyer.get("identity_kind") or "domestic"
    if buyer_kind == "domestic":
        request_buyer = {
            "kind": "domestic",
            "taxId": tax_id(buyer.get("tax_id"), "RNC o cédula del cliente"),
            "legalName": text(buyer.get("legal_name"), "razón social del cliente", 150),
        }
    elif buyer_kind == "foreign_diplomat":
        request_buyer = {
            "kind": "foreign_diplomat",
            "foreignId": text(buyer.get("foreign_identifier"), "identificación del diplomático", 20),
            "legalName": text(buyer.get("legal_name"), "nombre del diplomático", 150),
        }
    else:
        raise MappingError(
            "invoice_buyer_unsupported",
            "El Comprobante para Regímenes Especiales (E44) necesita un comprador dominicano o diplomático",
            "Elige una identidad admitida para el comprador E44.",
        )
    basis = snapshot.get("special_regime_basis")
    if (
        not isinstance(basis, dict)
        or basis.get("basis_kind") not in {"special_law", "ratified_contract", "ratified_agreement"}
        or not isinstance(basis.get("authority_reference"), str)
        or not basis["authority_reference"].strip()
    ):
        raise MappingError(
            "special_regime_eligibility_missing",
            "Falta la base legal del Comprobante para Regímenes Especiales (E44)",
            "Escribe la base legal y su referencia en la factura e inténtalo otra vez.",
        )
    items = []
    for line in fiscal_lines(snapshot, "44"):
        _require_billing_indicator(
            line,
            "4",
            "special_regime_tax_invalid",
            "Las líneas del Comprobante para Regímenes Especiales (E44) deben ser exentas",
            "Usa un impuesto exento en cada línea.",
        )
        item = _item(line, rate)
        additional = line.get("additional_tax_codes", [])
        if additional:
            if len(additional) > 2:
                raise MappingError(
                    "special_regime_additional_tax_invalid",
                    "E44 admite hasta dos códigos válidos de impuestos adicionales por línea",
                    "Revisa los impuestos adicionales de cada línea.",
                )
            item["additionalTaxCodes"] = additional
        items.append(item)
    request = _header(snapshot, "44", layout="a4")
    request.update(
        {
            "incomeType": _income_type(snapshot),
            "paymentTerms": _payment_terms(snapshot, rate),
            "buyer": request_buyer,
            "eligibility": {
                "basisKind": basis["basis_kind"],
                "authorityReference": basis["authority_reference"].strip(),
            },
            "items": items,
            "expectedTotals": _expected_totals(snapshot, rate),
        }
    )
    if foreign:
        request["foreignCurrency"] = foreign
    return request


def _government_request(snapshot: dict) -> dict:
    """E45: a sale to a government entity."""
    require_dop(snapshot)
    buyer = snapshot.get("buyer") or {}
    if buyer.get("identity_kind") not in (None, "domestic") or (
        buyer.get("identity_kind") is None and not buyer.get("tax_id")
    ):
        raise MappingError(
            "government_buyer_invalid",
            "La Factura Gubernamental (E45) necesita un cliente dominicano identificado",
            "Elige un cliente con RNC o cédula dominicana.",
        )
    request_buyer = {
        "taxId": tax_id(buyer.get("tax_id"), "RNC o cédula del cliente"),
        "legalName": text(buyer.get("legal_name"), "razón social del cliente", 150),
    }
    for key, target, maximum, label in (
        ("contact_name", "contactName", 80, "contacto del cliente"),
        ("email", "email", 80, "correo del cliente"),
        ("address", "address", 100, "dirección del cliente"),
        ("municipality_code", "municipalityCode", 6, "municipio del cliente"),
        ("province_code", "provinceCode", 6, "provincia del cliente"),
        ("purchase_order_number", "purchaseOrderNumber", 20, "orden de compra del cliente"),
        ("internal_code", "internalCode", 20, "código interno del cliente"),
    ):
        if buyer.get(key) not in (None, False) and str(buyer[key]).strip():
            request_buyer[target] = text(buyer[key], label, maximum)
    entity_kind = snapshot.get("government_entity_kind")
    authority = snapshot.get("government_authority_reference")
    if entity_kind not in GOVERNMENT_KINDS or not isinstance(authority, str) or not authority.strip():
        raise MappingError(
            "government_eligibility_invalid",
            "Falta la clasificación gubernamental de la Factura Gubernamental (E45)",
            "Elige la entidad gubernamental y escribe su referencia en la factura e inténtalo otra vez.",
        )
    request = _header(snapshot, "45", layout="a4")
    request.update(
        {
            "paymentTerms": _payment_terms(snapshot),
            "buyer": request_buyer,
            "governmentEligibility": {"entityKind": entity_kind, "authorityReference": authority.strip()},
            "items": _taxed_items(snapshot, "45"),
            "expectedTotals": _expected_totals(snapshot),
        }
    )
    if snapshot.get("income_type"):
        request["incomeType"] = _income_type(snapshot)
    return request


def _export_request(snapshot: dict) -> dict:
    """E46: a zero-rated export sale to a foreign buyer."""
    rate, foreign = exchange(snapshot)
    buyer = snapshot.get("buyer") or {}
    if buyer.get("identity_kind") != "foreign":
        raise MappingError(
            "export_buyer_invalid",
            "La Factura de Exportación (E46) necesita un cliente extranjero identificado",
            "Elige un cliente extranjero con nombre e identificación.",
        )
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
    items = []
    for line in fiscal_lines(snapshot, "46"):
        _require_billing_indicator(
            line,
            "3",
            "export_tax_invalid",
            "Las líneas de la Factura de Exportación (E46) deben llevar ITBIS tasa cero",
            "Usa un impuesto de tasa cero en cada línea.",
        )
        items.append(_item(line, rate))
    request = _header(snapshot, "46", layout="a4")
    request.update(
        {
            "incomeType": _income_type(snapshot),
            "paymentTerms": _payment_terms(snapshot, rate),
            "buyer": {
                "kind": "foreign",
                "foreignId": text(buyer.get("foreign_identifier"), "identificación del cliente del exterior", 20),
                "legalName": text(buyer.get("legal_name"), "razón social del cliente del exterior", 150),
            },
            "eligibility": {
                "exporterKind": eligibility["exporter_kind"],
                "authorityReference": eligibility["authority_reference"].strip(),
            },
            "items": items,
            "expectedTotals": _expected_totals(snapshot, rate),
        }
    )
    if foreign:
        request["foreignCurrency"] = foreign
    return request


def _foreign_payment_request(snapshot: dict) -> dict:
    """E47: a payment for services to a beneficiary abroad, with the ISR withheld at source."""
    rate, foreign = exchange(snapshot)
    payee = snapshot.get("foreign_payee") or {}
    basis = snapshot.get("withholding_basis")
    if (
        not isinstance(basis, dict)
        or basis.get("basis_kind") != "dominican_source_income"
        or not isinstance(basis.get("authority_reference"), str)
        or not basis["authority_reference"].strip()
    ):
        raise MappingError(
            "withholding_basis_invalid",
            "Falta la referencia legal de la retención del Comprobante para Pagos al Exterior (E47)",
            "Escribe la referencia legal de la retención en la factura e inténtalo otra vez.",
        )
    weights = []
    items = []
    for entry, line in zip(snapshot.get("lines", []), fiscal_lines(snapshot, "47"), strict=True):
        _require_billing_indicator(
            line,
            "4",
            "foreign_payment_tax_invalid",
            "Las líneas del Comprobante para Pagos al Exterior (E47) deben ser exentas",
            "Usa un impuesto exento en cada línea.",
        )
        if line["kind"] != "service":
            raise MappingError(
                "foreign_payment_requires_service",
                "Cada línea del Comprobante para Pagos al Exterior (E47) debe ser un servicio",
                "Selecciona un producto de servicio para cada línea del Comprobante para Pagos al Exterior (E47).",
            )
        weights.append(Decimal(decimal_text(entry.get("income_tax_withheld", "0.00"), 2, "ISR retenido")))
        items.append(_item(line, rate))
    # The ISR is converted to DOP once and shared out by line, so the lines add up to the converted total.
    for item, withheld in zip(
        items, allocate_cumulatively(money(sum(weights, Decimal("0")) * rate), weights), strict=True
    ):
        item["incomeTaxWithheld"] = format(withheld, ".2f")
    request = _header(snapshot, "47", layout="a4")
    request.update(
        {
            "foreignPayee": {
                "foreignId": text(payee.get("foreign_identifier"), "identificación del beneficiario del exterior", 20),
                "legalName": text(payee.get("legal_name"), "nombre del beneficiario del exterior", 150),
            },
            "withholdingBasis": {
                "basisKind": "dominican_source_income",
                "authorityReference": basis["authority_reference"].strip(),
            },
            "items": items,
            "expectedTotals": _expected_totals(snapshot, rate),
        }
    )
    terms = _payment_terms(snapshot, rate, optional=True)
    if terms:
        request["paymentTerms"] = terms
    if foreign:
        request["foreignCurrency"] = foreign
    return request

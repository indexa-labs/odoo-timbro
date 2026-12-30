# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

# `_lt` only marks text for extraction; the Odoo layer translates it with `env._` (see `mapping_error_text`).
# pylint: disable=prefer-env-translation

"""Build the Timbro Invoice API request of each e-CF type from an Odoo snapshot.

Odoo owns commercial calculation; Timbro owns fiscal canonicalization.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

from .errors import MappingError, _lt
from .totals import allocate_cumulatively, currency_fiscal_totals, fiscal_totals
from .values import (
    CONTINGENCY_E_TO_B_PREFIX,
    EXPORTER_KINDS,
    GOVERNMENT_ENTITY_KINDS,
    PAYMENT_METHODS,
    SPECIAL_REGIME_BASIS_KINDS,
    TAX_KINDS,
    UUID_RE,
    contact_details,
    decimal_text,
    document_type,
    exchange,
    fiscal_lines,
    iso_date,
    location_code,
    money,
    normalize_isr_type_code,
    payment_allocations,
    payment_type,
    snapshot_money,
    tax_id,
    text,
)

ONE = Decimal("1")
# One mapping per label set: a marker call that a tuple follows confuses the translation extractor.
CUSTOMER_LABELS = {
    "contact_name": _lt("customer contact"),
    "municipality_code": _lt("customer municipality"),
    "province_code": _lt("customer province"),
    "purchase_order_number": _lt("customer purchase order"),
    "internal_code": _lt("customer internal code"),
}
SUPPLIER_LABELS = {
    "contact_name": _lt("supplier contact"),
    "internal_code": _lt("supplier internal code"),
}
WITHHELD_LABELS = {"itbis_withheld": _lt("withheld ITBIS"), "income_tax_withheld": _lt("withheld ISR")}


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


def _header(snapshot: dict, code: str, *, layout: str, rate: Decimal = ONE) -> dict:
    source_id = text(snapshot.get("source_id"), _lt("invoice reference"), 128)
    version = text(snapshot.get("source_version"), _lt("invoice version"), 128)
    currency = str(snapshot.get("currency") or "DOP").upper()
    header = {
        # Each later version replaces a closed Invoice, and Timbro gives every Invoice its own reference.
        "invoiceReference": source_id if version == "v1" else f"{source_id}:{version}",
        "type": f"E{code}",
        "source": {"id": source_id, "version": version},
        "currency": currency,
        "pdfLayout": layout,
    }
    if currency != "DOP":
        header["exchangeRate"] = {"rate": format(rate, ".4f")}
    return header


def _income_type(snapshot: dict) -> str:
    return text(snapshot.get("income_type") or "01", _lt("income type"), 2)


def _expected_totals(snapshot: dict, rate: Decimal = ONE, *, include_fiscal: bool = True) -> dict[str, str]:
    result = {
        key: format(snapshot_money(snapshot.get(field)), ".2f")
        for key, field in (
            ("net", "amount_untaxed"),
            ("tax", "amount_tax"),
            ("total", "amount_total"),
            ("nonBillable", "amount_non_billable"),
        )
    }
    if include_fiscal and str(snapshot.get("currency") or "DOP").upper() != "DOP":
        code = document_type(snapshot)
        lines = fiscal_lines(snapshot, code)
        totals = currency_fiscal_totals(lines, rate).fiscal
        result["fiscal"] = {
            "net": format(totals.base, ".2f"),
            "tax": format(totals.tax, ".2f"),
            "total": format(totals.total, ".2f"),
        }
    return result


def _payment_terms(
    snapshot: dict, rate: Decimal = ONE, *, optional: bool = False, with_allocations: bool = True
) -> dict | None:
    """The terms of TipoPago: immediate with its payments, credit until a date, or free."""
    kind = payment_type(snapshot, optional=optional)
    allocations = payment_allocations(snapshot) if with_allocations else []
    if kind == "1" or (kind is None and allocations):
        terms = {"type": "immediate"}
        if allocations:
            if str(snapshot.get("currency") or "DOP").upper() == "DOP":
                amounts = [money(allocation["amount"] * rate) for allocation in allocations]
            else:
                totals = currency_fiscal_totals(fiscal_lines(snapshot, document_type(snapshot)), rate)
                source_total = sum((allocation["amount"] for allocation in allocations), Decimal("0"))
                if source_total != snapshot_money(snapshot.get("amount_total")) or source_total != totals.pricing.total:
                    raise MappingError(
                        "payment_allocation_total_mismatch",
                        _lt("The payments do not add up to the document total (%(total)s)"),
                        _lt("Correct the invoice payments and try again."),
                        total=totals.pricing.total,
                    )
                amounts = allocate_cumulatively(
                    totals.fiscal.total, [allocation["amount"] for allocation in allocations]
                )
            terms["allocations"] = [
                {"method": PAYMENT_METHODS[allocation["method"]], "amount": format(amount, ".2f")}
                for allocation, amount in zip(allocations, amounts, strict=True)
            ]
        return terms
    if kind == "2":
        return {"type": "credit", "dueOn": iso_date(snapshot.get("payment_due"), _lt("payment due date"))}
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
    if line["additional_description"]:
        item["additionalDescription"] = line["additional_description"]
    if line["internal_code"]:
        item["itemCodes"] = [{"typeCode": "Interna", "code": line["internal_code"]}]
    if "discount" in line:
        discount = Decimal(line["discount"])
        adjustment = {"kind": "percentage", "percentage": format(abs(discount), "f")}
        item["adjustments"] = {"discounts" if discount > 0 else "surcharges": [adjustment]}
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
                    _lt("The additional tax of line %(line)s is not allowed on E%(document_type)s"),
                    _lt("Remove additional taxes other than the legal tip."),
                    line=line["source_line_id"],
                    document_type=code,
                )
            item["legalTip"] = True
        items.append(item)
    return items


def _require_billing_indicator(line: dict, indicator: str, code: str, message: str, action: str) -> None:
    if line["billing_indicator"] != indicator:
        raise MappingError(code, message, action)


def _identified_buyer(buyer: dict) -> dict | None:
    """A Dominican or foreign buyer named by its identification, or None for any other buyer."""
    kind = buyer.get("identity_kind")
    if kind == "domestic" or (kind is None and buyer.get("tax_id")):
        identification = {"kind": "domestic", "taxId": tax_id(buyer.get("tax_id"), _lt("customer RNC or cédula"))}
    elif kind == "foreign":
        identification = {
            "kind": "foreign",
            "foreignId": text(buyer.get("foreign_identifier"), _lt("customer foreign identification"), 20),
        }
    else:
        return None
    return identification | {"legalName": text(buyer.get("legal_name"), _lt("customer legal name"), 150)}


def _sale_buyer(snapshot: dict, code: str) -> dict | None:
    buyer = snapshot.get("buyer") or {}
    kind = buyer.get("identity_kind")
    supported = {"identity_kind", "tax_id", "legal_name"} | (
        {"email", "address"} if code == "31" else {"foreign_identifier"}
    )
    if any(value not in (None, False, "", []) for key, value in buyer.items() if key not in supported):
        raise MappingError(
            "invoice_buyer_field_unsupported",
            _lt("Timbro cannot accept all of this customer's data yet"),
            _lt("Remove the extra customer data or wait for Timbro to support it."),
        )
    if code == "31":
        if kind not in (None, "domestic"):
            raise MappingError(
                "invoice_buyer_unsupported",
                _lt("The Factura de Crédito Fiscal (E31) needs an identified Dominican customer"),
                _lt("Choose a customer with a Dominican RNC or cédula."),
            )
        result = {
            "taxId": tax_id(buyer.get("tax_id"), _lt("customer RNC or cédula")),
            "legalName": text(buyer.get("legal_name"), _lt("customer legal name"), 150),
        }
        return result | contact_details(buyer)
    identified = _identified_buyer(buyer)
    if identified or kind in (None, "anonymous"):
        return identified
    raise MappingError(
        "invoice_buyer_unsupported",
        _lt("The customer identity type is not allowed on the Factura de Consumo (E32)"),
        _lt("Use a final consumer, a Dominican customer, or a foreign customer."),
    )


def _require_dop_consumer_invoice(snapshot: dict, message: str, action: str) -> None:
    # Timbro refuses a foreign-priced Type 32 and any note against one until Ley 358-05 Art. 87 is settled.
    if str(snapshot.get("currency") or "DOP").upper() != "DOP":
        raise MappingError("consumer_invoice_currency_unsupported", message, action)


def _contingency_reference(snapshot: dict, code: str) -> dict | None:
    """Build the DGII code-4 referenceInformation block for a non-note contingency replacement."""
    contingency = snapshot.get("contingency_replacement")
    if not contingency:
        return None
    expected_b = CONTINGENCY_E_TO_B_PREFIX.get(code)
    if not expected_b or code in {"33", "34"}:
        raise MappingError(
            "contingency_document_type_unsupported",
            _lt("Type E%(document_type)s cannot carry a code-4 contingency reference"),
            _lt("Choose the electronic twin of the B-series contingency document and try again."),
            document_type=code,
        )
    if not isinstance(contingency, dict):
        raise MappingError(
            "contingency_reference_invalid",
            _lt("The contingency replacement reference is invalid"),
            _lt("Link the invoice to a posted contingency B-series document and try again."),
        )
    fiscal_number = re.sub(r"[\s-]+", "", str(contingency.get("fiscal_number") or "")).upper()
    if not re.fullmatch(r"B\d{10}", fiscal_number) or not fiscal_number.startswith(expected_b):
        raise MappingError(
            "contingency_prefix_mismatch",
            _lt("A contingency replacement E%(document_type)s must reference a %(expected)s document"),
            _lt("Select a %(expected)s contingency document and try again."),
            document_type=code,
            expected=expected_b,
        )
    environment = contingency.get("environment")
    if environment not in ("production", "sandbox"):
        raise MappingError(
            "contingency_environment_invalid",
            _lt("The contingency replacement environment must be production or sandbox"),
            _lt("Check the Timbro connection mode and try again."),
        )
    return {
        "attribution": {
            "kind": "external_document",
            "issuerTaxId": tax_id(contingency.get("issuer_tax_id"), _lt("issuer RNC or cédula")),
            "environment": environment,
            "sourceReference": text(contingency.get("source_reference"), _lt("contingency source reference"), 128),
        },
        "fiscalNumber": fiscal_number,
        "issuedOn": iso_date(contingency.get("issued_on"), _lt("original issue date")),
        "modificationCode": "4",
    }


def _sale_request(snapshot: dict, code: str) -> dict:
    """E31, priced in DOP or in another currency the DGII accepts, and E32, priced in DOP."""
    if code == "32":
        _require_dop_consumer_invoice(
            snapshot,
            _lt("The Factura de Consumo (E32) is issued in Dominican pesos"),
            _lt("Change the invoice currency to DOP."),
        )
    rate, _currency = exchange(snapshot)
    request = _header(snapshot, code, layout="receipt80mm" if code == "32" else "a4", rate=rate)
    request["incomeType"] = _income_type(snapshot)
    buyer = _sale_buyer(snapshot, code)
    if buyer:
        request["buyer"] = buyer
    request["paymentTerms"] = _payment_terms(snapshot, rate)
    request["items"] = _taxed_items(snapshot, code)
    request["expectedTotals"] = _expected_totals(snapshot, rate)
    if reference := _contingency_reference(snapshot, code):
        request["referenceInformation"] = reference
    return request


def _note_request(snapshot: dict, code: str) -> dict:
    """E33 and E34: a debit or credit note on an invoice Timbro accepted, or on an e-CF/B-note outside Timbro."""
    if snapshot.get("contingency_replacement"):
        raise MappingError(
            "contingency_reference_not_applicable",
            _lt("A contingency replacement note uses externalOriginal with code 4 instead of referenceInformation"),
            _lt("Rebuild the contingency replacement note snapshot and try again."),
        )
    original_id = snapshot.get("affected_invoice_id")
    external = snapshot.get("external_original")
    if external and str(external.get("fiscal_number") or "").startswith("E32"):
        _require_dop_consumer_invoice(
            snapshot,
            _lt("Notes on a Factura de Consumo (E32) are issued in Dominican pesos"),
            _lt("Change the note currency to DOP."),
        )
    rate, _currency = exchange(snapshot)
    correction = str(snapshot.get("adjustment_correction") or ("cancel" if code == "34" else "correct_amounts"))
    if correction == "contingency_replacement":
        if original_id:
            raise MappingError(
                "contingency_original_invoice_forbidden",
                _lt("A code-4 contingency replacement note cannot reference an internal Timbro invoice"),
                _lt("Remove the original Timbro invoice link and keep only the contingency B-series NCF."),
            )
        if not external:
            raise MappingError(
                "contingency_original_missing",
                _lt("A code-4 contingency replacement note needs the original B-series NCF and issue date"),
                _lt("Link the note to the posted contingency B-series document and try again."),
            )
        expected_b = CONTINGENCY_E_TO_B_PREFIX[code]
        orig_ncf = re.sub(r"[\s-]+", "", str(external.get("fiscal_number") or "")).upper()
        if not re.fullmatch(r"B\d{10}", orig_ncf) or not orig_ncf.startswith(expected_b):
            raise MappingError(
                "contingency_prefix_mismatch",
                _lt("A contingency replacement E%(document_type)s must reference a %(expected)s document"),
                _lt("Select a %(expected)s contingency document and try again."),
                document_type=code,
                expected=expected_b,
            )
        modification_code = "4"
        external = {**external, "fiscal_number": orig_ncf}
    else:
        if not external and (not original_id or not UUID_RE.fullmatch(str(original_id))):
            raise MappingError(
                "affected_invoice_missing",
                _lt("The note needs the original invoice accepted by Timbro"),
                _lt("Link the note to the original invoice and try again."),
            )
        modification_code = {"cancel": "1", "correct_text": "2", "correct_amounts": "3"}.get(correction)
        if modification_code not in {"33": {"2", "3"}, "34": {"1", "2", "3"}}[code]:
            raise MappingError(
                "adjustment_correction_invalid",
                _lt("That correction type is not allowed on this document"),
                _lt("Choose another correction type and try again."),
            )
    request = _header(snapshot, code, layout="a4", rate=rate)
    request.update(
        {
            "incomeType": _income_type(snapshot),
            "modificationCode": modification_code,
            "reason": text(snapshot.get("adjustment_reason"), _lt("correction reason"), 90),
            # A credit note carries no payment table.
            "paymentTerms": _payment_terms(snapshot, rate, with_allocations=code != "34"),
            "items": _taxed_items(snapshot, code),
            # Partial foreign credit notes against an internal original use Timbro's per-group remainder balances.
            "expectedTotals": _expected_totals(snapshot, rate, include_fiscal=not (code == "34" and not external)),
        }
    )
    if external:
        request["externalOriginal"] = _external_original(external, snapshot)
    else:
        request["originalInvoiceId"] = str(original_id)
    return request


def _external_original(external: dict, snapshot: dict) -> dict:
    """The original of a note that Timbro did not issue: its e-NCF, issue date, and buyer.

    The DGII asks for the original's total only on a note against a consumer invoice (E32).
    """
    fiscal_number = text(external.get("fiscal_number"), _lt("original e-NCF"), 13)
    original = {
        "fiscalNumber": fiscal_number,
        "issuedOn": iso_date(external.get("issued_on"), _lt("original issue date")),
    }
    if fiscal_number.startswith("E32"):
        original["total"] = format(snapshot_money(external.get("total")), ".2f")
    buyer = _identified_buyer(snapshot.get("buyer") or {})
    if buyer:
        original["buyer"] = buyer
    return original


def _purchase_request(snapshot: dict) -> dict:
    """E41: a purchase from a supplier who does not issue e-CF, with the ITBIS and ISR the buyer withholds."""
    rate, currency = exchange(snapshot)
    supplier = snapshot.get("supplier") or {}
    municipality = location_code(supplier.get("municipality_code"), _lt("municipality"))
    province = location_code(supplier.get("province_code"), _lt("province"))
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
            _lt("The supplier's municipality and province codes do not match each other"),
            _lt("Choose a municipality from DGII Table III that belongs to the given province."),
        )
    request_supplier = {
        "taxId": tax_id(supplier.get("identity_number"), _lt("supplier RNC or cédula")),
        "legalName": text(supplier.get("legal_name"), _lt("supplier legal name"), 150),
    }
    for key, target, maximum in (
        ("contact_name", "contactName", 80),
        ("internal_code", "internalCode", 20),
    ):
        if supplier.get(key) not in (None, False, ""):
            request_supplier[target] = text(supplier[key], SUPPLIER_LABELS[key], maximum)
    request_supplier |= contact_details(supplier)
    if municipality:
        request_supplier["municipalityCode"] = municipality
    if province:
        request_supplier["provinceCode"] = province

    lines = fiscal_lines(snapshot, "41")
    items = []
    itbis_weights: list[tuple[int, Decimal]] = []
    isr_weights: list[tuple[int, Decimal]] = []
    bovine_indices: set[int] = set()
    for index, (entry, line) in enumerate(zip(snapshot.get("lines", []), lines, strict=True)):
        item = _item(line, tax="kind")
        for key, target, bucket in (
            ("itbis_withheld", "itbisAmount", itbis_weights),
            ("income_tax_withheld", "incomeTaxAmount", isr_weights),
        ):
            if entry.get(key) is None:
                continue
            amount = Decimal(decimal_text(entry[key], 2, WITHHELD_LABELS[key]))
            if target == "incomeTaxAmount" and amount > 0 and line["kind"] != "service":
                # Norma General 04-25 allows 1% ISR withholding (type 09) on bovine goods lines.
                isr_types = {
                    code
                    for raw in (entry.get("income_tax_withholding_types") or ())
                    if (code := normalize_isr_type_code(raw))
                }
                if isr_types != {"09"}:
                    raise MappingError(
                        "income_tax_withholding_not_applicable",
                        _lt("The ISR withholding of the Comprobante de Compras (E41) applies only to services"),
                        _lt("Use a service product to withhold ISR, or correct the line's withholding."),
                    )
                bovine_indices.add(index)
            if amount != 0 or target == "itbisAmount":
                bucket.append((index, amount))
        items.append(item)

    # Item withholdings on E41 are always sent to Timbro in DOP, allocated cumulatively so lines sum to the DOP total.
    # On foreign E41, derive 100% ITBIS withholding from the authoritative fiscal DOP tax so fractional cents in the
    # pricing currency never diverge from expectedTotals.fiscal.tax.
    fiscal_totals_pair = currency_fiscal_totals(lines, rate) if currency != "DOP" else None
    for target, bucket in (("itbisAmount", itbis_weights), ("incomeTaxAmount", isr_weights)):
        if not bucket:
            continue
        weights = [amount for _, amount in bucket]
        source_total = sum(weights, Decimal("0"))
        if (
            target == "itbisAmount"
            and fiscal_totals_pair is not None
            and source_total == fiscal_totals_pair.pricing.tax
        ):
            dop_total = fiscal_totals_pair.fiscal.tax
        else:
            dop_total = money(source_total * rate)
        allocated = allocate_cumulatively(dop_total, weights)
        for (item_index, _weight), converted in zip(bucket, allocated, strict=True):
            if target == "incomeTaxAmount" and item_index in bovine_indices:
                # Enforce the 1% bovine goods ceiling per line after DOP allocation to match Stamp.
                bovine_line = [lines[item_index]]
                bovine_dop_base = (
                    currency_fiscal_totals(bovine_line, rate).fiscal.base
                    if currency != "DOP"
                    else fiscal_totals(bovine_line).base
                )
                max_bovine_isr = money(bovine_dop_base * Decimal("0.01"))
                if converted > max_bovine_isr:
                    raise MappingError(
                        "bovine_isr_exceeds_1_pct",
                        _lt(
                            "The bovine ISR withholding (type 09, Norma 04-25) of %(withheld)s exceeds 1%% of the "
                            "goods base (%(ceiling)s)"
                        ),
                        _lt("Use the 1%% bovine ISR withholding on goods lines, or correct the line's withholding."),
                        withheld=f"RD$ {converted:,.2f}",
                        ceiling=f"RD$ {max_bovine_isr:,.2f}",
                    )
            if converted != 0 or target == "itbisAmount":
                items[item_index].setdefault("withholding", {})[target] = format(converted, ".2f")

    # DGII rejects Type 41 service lines that omit MontoISRRetenido (error 272),
    # whereas goods lines without bovine ISR must omit it.
    for item_index, line in enumerate(lines):
        if line["kind"] == "service":
            items[item_index].setdefault("withholding", {}).setdefault("incomeTaxAmount", "0.00")

    request = _header(snapshot, "41", layout="receipt80mm", rate=rate)
    request.update(
        {
            "paymentTerms": _payment_terms(snapshot, rate),
            "supplier": request_supplier,
            "items": items,
            "expectedTotals": _expected_totals(snapshot, rate),
        }
    )
    return request


def _minor_expense_request(snapshot: dict) -> dict:
    """E43: minor expenses, all exempt, paid at once or free."""
    rate, _currency = exchange(snapshot)
    terms = _payment_terms(snapshot, rate, optional=True, with_allocations=False)
    if terms and terms["type"] == "credit":
        raise MappingError(
            "invoice_payment_terms_unsupported",
            _lt("The Comprobante para Gastos Menores (E43) does not allow credit payment terms"),
            _lt("Remove the credit term from the Comprobante para Gastos Menores (E43)."),
        )
    items = []
    for line in fiscal_lines(snapshot, "43"):
        _require_billing_indicator(
            line,
            "4",
            "minor_expense_tax_invalid",
            _lt("The lines of the Comprobante para Gastos Menores (E43) must be exempt"),
            _lt("Use an exempt tax on each line."),
        )
        items.append(_item(line))
    request = _header(snapshot, "43", layout="receipt80mm", rate=rate)
    request.update(
        {
            "issuedOn": iso_date(snapshot.get("issued_on"), _lt("issue date")),
            "items": items,
            "expectedTotals": _expected_totals(snapshot, rate),
        }
    )
    if terms:
        request["paymentTerms"] = terms
    return request


def _special_regime_request(snapshot: dict) -> dict:
    """E44: an exempt sale to a buyer under a special tax regime, or to a foreign diplomat."""
    rate, _currency = exchange(snapshot)
    buyer = snapshot.get("buyer") or {}
    buyer_kind = buyer.get("identity_kind") or "domestic"
    if buyer_kind == "domestic":
        request_buyer = {
            "kind": "domestic",
            "taxId": tax_id(buyer.get("tax_id"), _lt("customer RNC or cédula")),
            "legalName": text(buyer.get("legal_name"), _lt("customer legal name"), 150),
        }
    elif buyer_kind == "foreign_diplomat":
        request_buyer = {
            "kind": "foreign_diplomat",
            "foreignId": text(buyer.get("foreign_identifier"), _lt("diplomat identification"), 20),
            "legalName": text(buyer.get("legal_name"), _lt("diplomat name"), 150),
        }
    else:
        raise MappingError(
            "invoice_buyer_unsupported",
            _lt("The Comprobante para Regímenes Especiales (E44) needs a Dominican or diplomatic buyer"),
            _lt("Choose a supported identity for the buyer of the Comprobante para Regímenes Especiales (E44)."),
        )
    basis = snapshot.get("special_regime_basis")
    if (
        not isinstance(basis, dict)
        or basis.get("basis_kind") not in dict(SPECIAL_REGIME_BASIS_KINDS)
        or not isinstance(basis.get("authority_reference"), str)
        or not basis["authority_reference"].strip()
    ):
        raise MappingError(
            "special_regime_eligibility_missing",
            _lt("The legal basis of the Comprobante para Regímenes Especiales (E44) is missing"),
            _lt("Enter the legal basis and its reference on the invoice and try again."),
        )
    items = []
    for line in fiscal_lines(snapshot, "44"):
        _require_billing_indicator(
            line,
            "4",
            "special_regime_tax_invalid",
            _lt("The lines of the Comprobante para Regímenes Especiales (E44) must be exempt"),
            _lt("Use an exempt tax on each line."),
        )
        item = _item(line)
        additional = line.get("additional_tax_codes", [])
        if additional:
            if len(additional) > 2:
                raise MappingError(
                    "special_regime_additional_tax_invalid",
                    _lt(
                        "The Comprobante para Regímenes Especiales (E44) allows up to two valid additional tax codes "
                        "per line"
                    ),
                    _lt("Check the additional taxes on each line."),
                )
            item["additionalTaxCodes"] = additional
        items.append(item)
    request = _header(snapshot, "44", layout="a4", rate=rate)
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
    if reference := _contingency_reference(snapshot, "44"):
        request["referenceInformation"] = reference
    return request


def _government_request(snapshot: dict) -> dict:
    """E45: a sale to a government entity."""
    rate, _currency = exchange(snapshot)
    buyer = snapshot.get("buyer") or {}
    if buyer.get("identity_kind") not in (None, "domestic") or (
        buyer.get("identity_kind") is None and not buyer.get("tax_id")
    ):
        raise MappingError(
            "government_buyer_invalid",
            _lt("The Comprobante Gubernamental (E45) needs an identified Dominican customer"),
            _lt("Choose a customer with a Dominican RNC or cédula."),
        )
    request_buyer = {
        "taxId": tax_id(buyer.get("tax_id"), _lt("customer RNC or cédula")),
        "legalName": text(buyer.get("legal_name"), _lt("customer legal name"), 150),
    }
    for key, target, maximum in (
        ("contact_name", "contactName", 80),
        ("municipality_code", "municipalityCode", 6),
        ("province_code", "provinceCode", 6),
        ("purchase_order_number", "purchaseOrderNumber", 20),
        ("internal_code", "internalCode", 20),
    ):
        if buyer.get(key) not in (None, False) and str(buyer[key]).strip():
            request_buyer[target] = text(buyer[key], CUSTOMER_LABELS[key], maximum)
    request_buyer |= contact_details(buyer)
    entity_kind = snapshot.get("government_entity_kind")
    authority = snapshot.get("government_authority_reference")
    if entity_kind not in dict(GOVERNMENT_ENTITY_KINDS) or not isinstance(authority, str) or not authority.strip():
        raise MappingError(
            "government_eligibility_invalid",
            _lt("The government classification of the Comprobante Gubernamental (E45) is missing"),
            _lt("Choose the government entity, enter its reference on the invoice, and try again."),
        )
    request = _header(snapshot, "45", layout="a4", rate=rate)
    request.update(
        {
            "paymentTerms": _payment_terms(snapshot, rate),
            "buyer": request_buyer,
            "governmentEligibility": {"entityKind": entity_kind, "authorityReference": authority.strip()},
            "items": _taxed_items(snapshot, "45"),
            "expectedTotals": _expected_totals(snapshot, rate),
        }
    )
    if snapshot.get("income_type"):
        request["incomeType"] = _income_type(snapshot)
    if reference := _contingency_reference(snapshot, "45"):
        request["referenceInformation"] = reference
    return request


def _export_request(snapshot: dict) -> dict:
    """E46: a zero-rated export sale to a foreign buyer."""
    rate, _currency = exchange(snapshot)
    buyer = snapshot.get("buyer") or {}
    if buyer.get("identity_kind") != "foreign":
        raise MappingError(
            "export_buyer_invalid",
            _lt("The Comprobante para Exportaciones (E46) needs an identified foreign customer"),
            _lt("Choose a foreign customer with a name and identification."),
        )
    eligibility = snapshot.get("export_eligibility")
    if (
        not isinstance(eligibility, dict)
        or eligibility.get("exporter_kind") not in dict(EXPORTER_KINDS)
        or not isinstance(eligibility.get("authority_reference"), str)
        or not eligibility["authority_reference"].strip()
    ):
        raise MappingError(
            "export_eligibility_invalid",
            _lt("The exporter classification of the Comprobante para Exportaciones (E46) is missing"),
            _lt("Choose the exporter classification, enter its reference on the invoice, and try again."),
        )
    items = []
    for line in fiscal_lines(snapshot, "46"):
        _require_billing_indicator(
            line,
            "3",
            "export_tax_invalid",
            _lt("The lines of the Comprobante para Exportaciones (E46) must carry zero-rated ITBIS"),
            _lt("Use a zero-rate tax on each line."),
        )
        items.append(_item(line))
    request = _header(snapshot, "46", layout="a4", rate=rate)
    request.update(
        {
            "incomeType": _income_type(snapshot),
            "paymentTerms": _payment_terms(snapshot, rate),
            "buyer": {
                "kind": "foreign",
                "foreignId": text(buyer.get("foreign_identifier"), _lt("foreign customer identification"), 20),
                "legalName": text(buyer.get("legal_name"), _lt("foreign customer legal name"), 150),
            },
            "eligibility": {
                "exporterKind": eligibility["exporter_kind"],
                "authorityReference": eligibility["authority_reference"].strip(),
            },
            "items": items,
            "expectedTotals": _expected_totals(snapshot, rate),
        }
    )
    if reference := _contingency_reference(snapshot, "46"):
        request["referenceInformation"] = reference
    return request


def _foreign_payment_request(snapshot: dict) -> dict:
    """E47: a payment for services to a beneficiary abroad, with the ISR withheld at source."""
    rate, _currency = exchange(snapshot)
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
            _lt("The legal reference of the withholding of the Comprobante para Pagos al Exterior (E47) is missing"),
            _lt("Enter the legal reference of the withholding on the invoice and try again."),
        )
    weights = []
    items = []
    for entry, line in zip(snapshot.get("lines", []), fiscal_lines(snapshot, "47"), strict=True):
        _require_billing_indicator(
            line,
            "4",
            "foreign_payment_tax_invalid",
            _lt("The lines of the Comprobante para Pagos al Exterior (E47) must be exempt"),
            _lt("Use an exempt tax on each line."),
        )
        if line["kind"] != "service":
            raise MappingError(
                "foreign_payment_requires_service",
                _lt("Each line of the Comprobante para Pagos al Exterior (E47) must be a service"),
                _lt("Select a service product for each line of the Comprobante para Pagos al Exterior (E47)."),
            )
        weights.append(Decimal(decimal_text(entry.get("income_tax_withheld", "0.00"), 2, _lt("withheld ISR"))))
        items.append(_item(line))
    # The ISR is converted to DOP once and shared out by line, so the lines add up to the converted total.
    for item, withheld in zip(
        items, allocate_cumulatively(money(sum(weights, Decimal("0")) * rate), weights), strict=True
    ):
        item["incomeTaxWithheld"] = format(withheld, ".2f")
    request = _header(snapshot, "47", layout="a4", rate=rate)
    request.update(
        {
            "issuedOn": iso_date(snapshot.get("issued_on"), _lt("issue date")),
            "foreignPayee": {
                "foreignId": text(payee.get("foreign_identifier"), _lt("foreign payee identification"), 20),
                "legalName": text(payee.get("legal_name"), _lt("foreign payee name"), 150),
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
    return request

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

# `_lt` only marks text for extraction; the Odoo layer translates it with `env._` (see `mapping_error_text`).
# pylint: disable=prefer-env-translation

import re
from decimal import Decimal

from odoo import fields, models
from odoo.exceptions import ValidationError
from odoo.addons.l10n_do_fiscal.models.account_tax import (
    DO_BASE_INVOICING_INDICATORS,
    DO_INDICATOR_TO_TREATMENT,
)
from odoo.addons.l10n_do_fiscal.tools.provinces import province_code_for_state

from ..mapping import (
    ANNULLABLE_PURCHASE_DOCUMENT_TYPES,
    CORRECTABLE_SALE_DOCUMENT_TYPES,
    PURCHASE_DOCUMENT_TYPES,
    TOTALS_CHECKED_DOCUMENT_TYPES,
    MappingError,
    allocate_cumulatively,
    build_issue_request,
    check_fiscal_totals,
    net_unit_price_from_total,
    normalize_isr_type_code,
)
from ..mapping.errors import _lt
from ..mapping.values import CONTINGENCY_E_TO_B_PREFIX, tax_id
from .projection import ACCEPTED_INVOICE_STATUSES

# The DGII refuses a free (3) TipoPago on the documents that give fiscal credit.
FISCAL_CREDIT_DOCUMENT_CODES = frozenset({"31", "33", "34", "45"})


def _street_address(partner):
    return ", ".join(part.strip() for part in (partner.street, partner.street2, partner.city) if part and part.strip())


class AccountMove(models.Model):
    _inherit = "account.move"

    def _timbro_buyer_snapshot(self, partner):
        buyer_entity = partner.commercial_partner_id
        identity = buyer_entity.l10n_do_buyer_identity
        # A cédula recorded only as an identifier is still the buyer's RNC.
        tax_id = buyer_entity._l10n_do_valid_domestic_tax_id() or buyer_entity._l10n_do_domestic_tax_id()
        if not buyer_entity.vat and not tax_id and identity not in ("foreign", "foreign_diplomat"):
            return {"identity_kind": "anonymous"}
        if buyer_entity._l10n_do_is_foreign_buyer() and buyer_entity.vat:
            return {
                "identity_kind": "foreign_diplomat" if identity == "foreign_diplomat" else "foreign",
                "foreign_identifier": buyer_entity.vat,
                "legal_name": buyer_entity.name,
            }
        buyer = {
            "legal_name": buyer_entity.name,
            "tax_id": tax_id or buyer_entity.vat,
        }
        if partner.email:
            buyer["email"] = partner.email
        if address := _street_address(partner):
            buyer["address"] = address
        return buyer

    def _timbro_purchase_snapshot(self):
        """Map Community account.move seams for E41, E43, and E47 workflows."""
        document_type = self.l10n_latam_document_type_id_code
        if document_type == "41":
            commercial = self.partner_id.commercial_partner_id
            if commercial.l10n_do_dgii_electronic_issuer:
                raise MappingError(
                    "purchase_supplier_registered",
                    _lt(
                        "The Comprobante de Compras (E41) applies only to unregistered suppliers, "
                        "and this supplier issues electronic invoices"
                    ),
                    _lt("Record the supplier's electronic invoice instead of issuing an E41."),
                )
            if (commercial.l10n_do_dgii_status or "").strip().upper() == "ACTIVO":
                raise MappingError(
                    "purchase_supplier_registered",
                    _lt(
                        "The Comprobante de Compras (E41) applies only to unregistered suppliers, "
                        "and this supplier is active with the DGII"
                    ),
                    _lt("Record the supplier's invoice instead of issuing an E41."),
                )
        lines = []
        weights = {"itbis": [], "income_tax": []}
        for line in self.invoice_line_ids.filtered(lambda candidate: candidate.display_type == "product"):
            taxes = line.tax_ids.flatten_taxes_hierarchy()
            base_taxes = taxes.filtered(
                lambda tax: not (tax.is_withholding_tax or tax._l10n_do_fiscal_withholding_kind())
            )
            if len(base_taxes) > 1 or (
                base_taxes and base_taxes.l10n_do_invoicing_indicator not in DO_BASE_INVOICING_INDICATORS
            ):
                raise MappingError(
                    "tax_treatment_missing",
                    _lt("The line “%(name)s” needs one ITBIS, zero-rated, or exempt tax, besides its withholdings"),
                    _lt(
                        "Open it in Invoicing › Configuration › Taxes, choose its e-CF invoicing indicator, "
                        "and try again."
                    ),
                    name=self._timbro_item_name(line),
                )
            treatment = DO_INDICATOR_TO_TREATMENT.get(base_taxes.l10n_do_invoicing_indicator) or "exempt"
            self._timbro_assert_quantity(line)
            itbis_withheld, income_tax_withheld, isr_types = self._timbro_line_withholding_breakdown(line)
            if (
                document_type == "41"
                and treatment not in {"itbis_18", "itbis_16"}
                and not line.currency_id.is_zero(itbis_withheld)
            ):
                # Norma General 05-19, art. 7, párrafo II: exempt and zero-rated lines retain 0.00.
                raise MappingError(
                    "purchase_itbis_withholding_mismatch",
                    _lt("The line “%(name)s” carries no ITBIS and cannot have an ITBIS withholding"),
                    _lt("Remove the ITBIS withholding from that line and try again."),
                    name=self._timbro_item_name(line),
                )
            if document_type != "41" and not line.currency_id.is_zero(itbis_withheld):
                raise MappingError(
                    "itbis_withholding_not_applicable",
                    _lt("Type E%(document_type)s does not allow an ITBIS withholding"),
                    _lt("Remove the ITBIS withholding from the line and try again."),
                    document_type=document_type,
                )
            if document_type == "43" and not line.currency_id.is_zero(income_tax_withheld):
                raise MappingError(
                    "income_tax_withholding_not_applicable",
                    _lt("The Comprobante para Gastos Menores (E43) does not allow an ISR withholding"),
                    _lt("Remove the ISR withholding from the line and try again."),
                )
            weights["itbis"].append(itbis_withheld)
            weights["income_tax"].append(income_tax_withheld)
            lines.append(
                {
                    "source_line_id": str(line.id),
                    "description": self._timbro_item_name(line),
                    "additional_description": line.name,
                    "internal_code": line.product_id.default_code or None,
                    "item_kind": line._l10n_do_timbro_item_kind(),
                    "measurement_unit": line.product_uom_id.l10n_do_unit_code,
                    "quantity": line.quantity,
                    **self._timbro_purchase_price(line, base_taxes),
                    "tax_treatment": treatment,
                    **({"income_tax_withholding_types": isr_types} if isr_types else {}),
                }
            )
        # The document states what the buyer withholds, whether the bill books it or its payment will.
        withheld = {kind: self.currency_id.round(sum(amounts)) for kind, amounts in weights.items()}
        booked = self._timbro_withheld_totals()
        rounding = self._timbro_cash_rounding()
        payment_type, payment_due = self._timbro_payment_terms()
        if document_type == "43" or (document_type == "47" and payment_type != "2"):
            # TipoPago is optional on E43 and E47, and Timbro refuses credit terms on an E43.
            payment_type, payment_due = None, None
        if document_type == "41" and not self.currency_id.is_zero(withheld["itbis"] - self._timbro_invoiced_itbis()):
            # Norma General 05-19, art. 7, párrafo II: E41 retains all invoiced ITBIS.
            raise MappingError(
                "purchase_itbis_withholding_mismatch",
                _lt("The Comprobante de Compras (E41) must withhold 100% of the invoiced ITBIS"),
                _lt(
                    "Add the 100% withholding to each line with ITBIS, for example “-100% ITBIS "
                    "(R293-11)”, or the “100% Compras” group."
                ),
            )
        for kind, key in (("itbis", "itbis_withheld"), ("income_tax", "income_tax_withheld")):
            total = Decimal(str(withheld[kind])).quantize(Decimal("0.01"))
            shares = allocate_cumulatively(total, weights[kind])
            if sum(shares, Decimal("0")) != total:
                raise MappingError(
                    "withholding_lines_mismatch",
                    _lt("The invoice withholdings do not match any of its lines"),
                    _lt("Put each withholding on the line that causes it and try again."),
                )
            for line, share in zip(lines, shares, strict=True):
                line[key] = share
        currency = self.currency_id.name
        exchange_rate = self._timbro_exchange_rate()
        return {
            "source_id": self._timbro_source_identity(),
            "source_version": self.timbro_source_version or "v1",
            "document_type": document_type,
            **({"issued_on": self.invoice_date} if document_type in {"43", "47"} else {}),
            "currency": currency,
            "exchange_rate": exchange_rate,
            "amount_untaxed": self.currency_id.round(self.amount_untaxed - rounding["untaxed"]),
            "amount_tax": self.currency_id.round(
                self.amount_tax - rounding["tax"] + booked["itbis"] + booked["income_tax"]
            ),
            "amount_total": self.currency_id.round(
                self.amount_total - rounding["untaxed"] - rounding["tax"] + booked["itbis"] + booked["income_tax"]
            ),
            "lines": lines,
            "payment_type": payment_type,
            "payment_due": payment_due,
            "supplier": {
                "identity_number": self.partner_id.vat,
                "legal_name": self.partner_id.name,
                "email": self.partner_id.email,
                "address": _street_address(self.partner_id),
                "municipality_code": self.partner_id.l10n_do_municipality_code,
                "province_code": self.partner_id.l10n_do_province_code
                or province_code_for_state(self.partner_id.state_id),
                "internal_code": self.partner_id.ref,
            },
            "foreign_payee": {"foreign_identifier": self.partner_id.vat, "legal_name": self.partner_id.name},
            "withholding_basis": {
                "basis_kind": "dominican_source_income",
                "authority_reference": self.l10n_do_withholding_authority_reference,
            },
        }

    def _timbro_affected_family_move(self, move):
        """Resolve a note chain to the original sales document family."""
        seen = set()
        while (
            move
            and move.id not in seen
            and move.l10n_latam_document_type_id_code in self._timbro_adjustment_document_codes
        ):
            seen.add(move.id)
            move = move.debit_origin_id or move.reversed_entry_id
        return move

    def _timbro_invoice_lines(self):
        """Return the commercial lines that belong to the fiscal snapshot.

        Optional integration modules can narrow this recordset for amounts that
        Odoo accounts for on the move but that are outside the e-CF content.
        """
        self.ensure_one()
        return self.invoice_line_ids.filtered(lambda candidate: candidate.display_type == "product")

    def _timbro_contingency_origin_snapshot(self, document_type):
        """Validate a linked contingency B-series origin and return its code-4 replacement payload."""
        self.ensure_one()
        origin = self.l10n_do_contingency_origin_move_id.sudo()
        expected_b_prefix = CONTINGENCY_E_TO_B_PREFIX.get(document_type)
        if not expected_b_prefix:
            raise MappingError(
                "contingency_document_type_unsupported",
                _lt("Type E%(document_type)s cannot replace a contingency B-series document"),
                _lt("Choose the matching electronic document type and try again."),
                document_type=document_type,
            )
        if origin.state != "posted":
            raise MappingError(
                "contingency_origin_not_posted",
                _lt("The contingency original document must be posted before issuing its replacement e-CF"),
                _lt("Post the original B-series document and try again."),
            )
        if origin.l10n_do_fiscal_ncf_state == "annulled":
            raise MappingError(
                "contingency_origin_annulled",
                _lt("The contingency original document's fiscal number has been voided"),
                _lt("Do not issue a code-4 replacement for a voided B-series document."),
            )
        try:
            self._l10n_do_fiscal_assert_current_contingency_replacement()
        except ValidationError as exc:
            raise MappingError(
                "contingency_replacement_superseded",
                _lt("This replacement e-CF is no longer active for its contingency document"),
                _lt("Use the current replacement e-CF linked to the original B-series document."),
            ) from exc
        if origin.move_type != self.move_type:
            raise MappingError(
                "contingency_origin_type_mismatch",
                _lt("The replacement e-CF must have the same document direction as the contingency original"),
                _lt("Use an invoice to replace an invoice, or a credit note to replace a credit note."),
            )
        if origin.company_id._l10n_do_tax_unit_anchor_id() != self.company_id._l10n_do_tax_unit_anchor_id():
            raise MappingError(
                "contingency_origin_tax_unit_mismatch",
                _lt("The replacement e-CF must belong to the same tax filing unit as the contingency original"),
                _lt("Issue the replacement e-CF from the same tax filing unit and try again."),
            )
        orig_ncf = re.sub(r"[\s-]+", "", (origin._l10n_do_get_ncf() or "")).upper()
        if not re.fullmatch(r"B\d{10}", orig_ncf) or not orig_ncf.startswith(expected_b_prefix):
            raise MappingError(
                "contingency_origin_ncf_invalid",
                _lt("The contingency original must have an 11-character %(expected)s NCF"),
                _lt("Check the original B-series document number and try again."),
                expected=expected_b_prefix,
            )
        if not origin.invoice_date:
            raise MappingError(
                "contingency_origin_date_missing",
                _lt("The contingency original document is missing its issue date"),
                _lt("Record the issue date on the original B-series document and try again."),
            )
        issuer_raw = (
            self.company_id.partner_id._l10n_do_valid_domestic_tax_id()
            or self.company_id.partner_id._l10n_do_domestic_tax_id()
            or self.company_id.vat
        )
        issuer_tax_id = tax_id(issuer_raw, _lt("issuer RNC or cédula"))
        effective_mode = self._timbro_effective_mode() or self.company_id._timbro_integration().mode
        return {
            "fiscal_number": orig_ncf,
            "issued_on": origin.invoice_date,
            "issuer_tax_id": issuer_tax_id,
            "environment": "production" if effective_mode == "live" else "sandbox",
            "source_reference": f"odoo:account.move:{origin.id}",
        }

    def _timbro_snapshot(self):
        self.ensure_one()
        document_type = self.l10n_latam_document_type_id_code
        if document_type not in self._timbro_supported_document_codes:
            raise MappingError(
                "document_type_missing",
                _lt("The invoice has no electronic document type"),
                _lt("Choose the document type (E31 to E47) and try again."),
            )
        contingency_info = (
            self._timbro_contingency_origin_snapshot(document_type)
            if self.l10n_do_contingency_origin_move_id
            else None
        )
        if document_type in PURCHASE_DOCUMENT_TYPES:
            return self._timbro_purchase_snapshot()
        buyer = self._timbro_buyer_snapshot(self.partner_id)
        if document_type == "44" and "identity_kind" not in buyer:
            buyer["identity_kind"] = "domestic"
        invoice_lines = self._timbro_invoice_lines()
        lines = []
        non_billable_net = 0
        non_billable_total = 0
        sign = -1 if self.is_refund() else 1
        for line in invoice_lines:
            additional_taxes = line.tax_ids.filtered("l10n_do_additional_tax_code")
            sale_withholdings = line.tax_ids.flatten_taxes_hierarchy().filtered(
                lambda tax: tax.is_withholding_tax or tax._l10n_do_fiscal_withholding_kind()
            )
            if sale_withholdings:
                raise MappingError(
                    "sale_withholding_unsupported",
                    _lt("Withholding taxes on sales are not supported on the e-CF yet"),
                    _lt("Remove “%(tax)s” from the line and try again."),
                    tax=sale_withholdings[0].name,
                )
            base_taxes = line.tax_ids - additional_taxes
            indicators = base_taxes.mapped("l10n_do_invoicing_indicator")
            treatment = (
                DO_INDICATOR_TO_TREATMENT.get(indicators[0])
                if len(indicators) == 1 and indicators[0] in DO_BASE_INVOICING_INDICATORS
                else None
            )
            if document_type != "44":
                if additional_taxes.filtered(lambda tax: tax.l10n_do_additional_tax_code != "001"):
                    raise MappingError(
                        "additional_tax_unsupported",
                        _lt(
                            "Special regime additional tax codes are used only on the Comprobante para "
                            "Regímenes Especiales (E44)"
                        ),
                        _lt("Remove that code from the line and try again."),
                    )
                if len(additional_taxes) > 1:
                    raise MappingError(
                        "additional_tax_unsupported",
                        _lt("A line has more than one legal tip"),
                        _lt("Keep a single legal tip per line and try again."),
                    )
                if additional_taxes:
                    if self.currency_id.name != "DOP":
                        raise MappingError(
                            "legal_tip_foreign_currency",
                            _lt("The legal tip is allowed only on invoices in Dominican pesos"),
                            _lt("Use DOP or remove the legal tip and try again."),
                        )
                    if len(base_taxes) != 1 or treatment not in {"itbis_18", "itbis_16", "zero_rated", "exempt"}:
                        raise MappingError(
                            "legal_tip_base_unsupported",
                            _lt("The legal tip needs a line with a single base tax"),
                            _lt(
                                "Use a single base tax on the line (ITBIS 18%, ITBIS 16%, zero rate, or "
                                "exempt) plus the 10% legal tip, and try again."
                            ),
                        )
                    legal_tax = additional_taxes[0]
                    if (
                        legal_tax.amount_type != "percent"
                        or legal_tax.amount != 10
                        or legal_tax.price_include
                        or legal_tax.include_base_amount
                        or legal_tax.type_tax_use != "sale"
                    ):
                        raise MappingError(
                            "legal_tip_configuration_invalid",
                            _lt(
                                "The legal tip must be a 10% sales tax that is not included in the price and "
                                "does not change the base"
                            ),
                            _lt(
                                "Set up the legal tip as a 10% tax that is not price-included and does not "
                                "affect the base, and try again."
                            ),
                        )
            if treatment == "non_billable":
                computed = self._timbro_tax_totals(line, base_taxes)
                if not line.currency_id.is_zero(computed["total_included"] - computed["total_excluded"]):
                    raise MappingError(
                        "non_billable_tax_mismatch",
                        _lt("A non-billable line cannot carry taxes"),
                        _lt("Use a zero-rate tax on that line and try again."),
                    )
                non_billable_net += sign * computed["total_excluded"]
                non_billable_total += sign * computed["total_included"]
            additional_codes = additional_taxes.mapped("l10n_do_additional_tax_code")
            if document_type == "44" and len(additional_codes) > 2:
                raise MappingError(
                    "special_regime_additional_tax_invalid",
                    _lt(
                        "A line of the Comprobante para Regímenes Especiales (E44) allows up to two "
                        "additional tax codes"
                    ),
                    _lt("Keep one or two codes on the line and try again."),
                )
            self._timbro_assert_quantity(line)
            lines.append(
                {
                    "source_line_id": line.id,
                    "description": self._timbro_item_name(line),
                    "additional_description": line.name,
                    "internal_code": line.product_id.default_code or None,
                    "item_kind": line._l10n_do_timbro_item_kind(),
                    "quantity": line.quantity,
                    "unit_price": line.price_unit,
                    "discount": line.discount,
                    "tax_included": treatment in {"itbis_18", "itbis_16"}
                    and self._timbro_price_includes_tax(base_taxes),
                    "tax_treatment": treatment,
                    "additional_tax_codes": additional_codes,
                    "measurement_unit": line.product_uom_id.l10n_do_unit_code,
                }
            )
        affected_move = self.debit_origin_id or self.reversed_entry_id
        affected_invoice_id = None
        external_original = None
        adjustment_correction = self.l10n_do_adjustment_correction
        adjustment_reason = self.l10n_do_adjustment_reason
        if document_type in self._timbro_adjustment_document_codes:
            if contingency_info:
                external_original = {
                    "fiscal_number": contingency_info["fiscal_number"],
                    "issued_on": contingency_info["issued_on"],
                }
                adjustment_correction = "contingency_replacement"
                adjustment_reason = "Reemplazo de comprobante emitido en contingencia"
                if buyer.get("identity_kind") == "foreign_diplomat":
                    buyer["identity_kind"] = "foreign"
            else:
                if affected_move.timbro_invoice_status == "imported":
                    # Issued before Timbro: the note names the original by its e-NCF and date.
                    external_original = {
                        "fiscal_number": affected_move.timbro_fiscal_number,
                        "issued_on": affected_move.invoice_date,
                        "total": abs(affected_move.amount_total_signed),
                    }
                elif not affected_move or affected_move.timbro_invoice_status not in ACCEPTED_INVOICE_STATUSES:
                    raise MappingError(
                        "affected_invoice_not_accepted",
                        _lt("The note is not linked to an invoice accepted by Timbro"),
                        _lt("Confirm the original invoice, wait for it to be accepted, and try again."),
                    )
                affected_invoice_id = affected_move.timbro_invoice_id or None
                family_move = self._timbro_affected_family_move(affected_move)
                affected_document_type = family_move.l10n_latam_document_type_id_code
                # Timbro annuls only an expense it signed, so one issued before Timbro stays refused below.
                annulment = (
                    self.move_type == "in_refund"
                    and not external_original
                    and affected_document_type in ANNULLABLE_PURCHASE_DOCUMENT_TYPES
                )
                if not annulment and affected_document_type not in CORRECTABLE_SALE_DOCUMENT_TYPES:
                    raise MappingError(
                        "affected_document_family_unsupported",
                        _lt("The original invoice is not a sales invoice that can be corrected"),
                        _lt("Link the note to an accepted invoice (E31, E32, E44, E45, or E46) and try again."),
                    )
                if annulment and self.l10n_do_adjustment_correction not in (False, "cancel"):
                    raise MappingError(
                        "adjustment_correction_invalid",
                        _lt("That correction type is not allowed on this document"),
                        _lt("Choose another correction type and try again."),
                    )
                # A minor expense names no buyer, so the note that annuls it names none either: Timbro reads the
                # original it annuls, its e-NCF and the date the DGII holds, from the e-CF it signed.
                buyer = (
                    {"identity_kind": "anonymous"}
                    if annulment
                    else self._timbro_buyer_snapshot(family_move.partner_id)
                )
                # E44 distinguishes a foreign diplomat on the original document.
                # E33/E34 use the common foreign-buyer shape while retaining the
                # accepted original operation as their authoritative reference.
                if buyer.get("identity_kind") == "foreign_diplomat":
                    buyer["identity_kind"] = "foreign"
        purchase_order_number = (self.ref or "").strip()
        # Invoicing sales orders without a customer reference fills `ref` with the
        # orders' own names, which are also the source documents. They are the
        # seller's numbers, not the buyer's purchase order.
        source_documents = {origin.strip() for origin in (self.invoice_origin or "").split(",")}
        if {part.strip() for part in purchase_order_number.split(",")} <= source_documents:
            purchase_order_number = ""
        if document_type == "45" and purchase_order_number:
            if len(purchase_order_number) > 20:
                raise MappingError(
                    "purchase_order_number_too_long",
                    _lt(
                        "On a Comprobante Gubernamental (E45), the customer reference is the purchase order number and "
                        "allows up to 20 characters"
                    ),
                    _lt("Shorten the customer reference and try again."),
                )
            buyer["purchase_order_number"] = purchase_order_number
        currency = self.currency_id.name
        exchange_rate = self._timbro_exchange_rate()
        rounding = self._timbro_cash_rounding()
        payment_type, payment_due = self._timbro_payment_terms()
        snapshot = {
            "source_id": self._timbro_source_identity(),
            "source_version": self.timbro_source_version or "v1",
            "document_type": document_type,
            "currency": currency,
            "exchange_rate": exchange_rate,
            "buyer": buyer,
            "payment_due": payment_due,
            "tax_rounding_method": self.company_id.tax_calculation_rounding_method,
            "amount_untaxed": self.currency_id.round(self.amount_untaxed - non_billable_net - rounding["untaxed"]),
            "amount_tax": self.currency_id.round(self.amount_tax - rounding["tax"]),
            "amount_total": self.currency_id.round(
                self.amount_total - non_billable_total - rounding["untaxed"] - rounding["tax"]
            ),
            "amount_non_billable": non_billable_total,
            "government_entity_kind": self.l10n_do_government_entity_kind,
            "government_authority_reference": self.l10n_do_government_authority_reference,
            "affected_invoice_id": affected_invoice_id,
            "external_original": external_original,
            "adjustment_correction": adjustment_correction,
            "adjustment_reason": adjustment_reason,
            "income_type": self.l10n_do_fiscal_income_type,
            "payment_type": payment_type,
            "withholding_basis": {
                "basis_kind": "dominican_source_income",
                "authority_reference": self.l10n_do_withholding_authority_reference,
            },
            "export_eligibility": {
                "exporter_kind": self.l10n_do_exporter_kind,
                "authority_reference": self.l10n_do_export_authority_reference,
            },
            "lines": lines,
        }
        if self.l10n_do_special_regime_basis_kind:
            snapshot["special_regime_basis"] = {
                "basis_kind": self.l10n_do_special_regime_basis_kind,
                "authority_reference": self.l10n_do_special_regime_authority_reference,
            }
        if contingency_info and document_type not in self._timbro_adjustment_document_codes:
            snapshot["contingency_replacement"] = contingency_info
        return snapshot

    def _timbro_exchange_rate(self):
        """Return the pesos per unit of the move's currency that Odoo booked it at, or None for a peso move."""
        if self.currency_id.name == "DOP":
            return None
        if self.company_currency_id.name != "DOP":
            raise MappingError(
                "company_currency_unsupported",
                _lt("Timbro needs your company's currency to be the Dominican peso (DOP)"),
                _lt("Change the company currency to DOP and try again."),
            )
        # Odoo falls back to a rate of 1 when the currency has no rate at all.
        if self.invoice_currency_rate == 1:
            raise MappingError(
                "exchange_rate_missing",
                _lt("There is no exchange rate for %(currency)s on the invoice date"),
                _lt("Wait for today's DGII rate or enter the rate on the invoice, and try again."),
                currency=self.currency_id.name,
            )
        return round(1 / self.invoice_currency_rate, 4)

    def _timbro_payment_terms(self):
        """Return the DGII TipoPago and, for credit, its due date.

        A document with nothing to pay is free (3) where the DGII allows it, one due after its date is on credit (2),
        and any other is cash (1).
        """
        if self.l10n_latam_document_type_id_code not in FISCAL_CREDIT_DOCUMENT_CODES and self.currency_id.is_zero(
            self.amount_total
        ):
            return "3", None
        if self.invoice_date_due and self.invoice_date_due > (self.invoice_date or fields.Date.context_today(self)):
            return "2", self.invoice_date_due
        return "1", None

    def _timbro_price_includes_tax(self, taxes):
        """Return whether Odoo reads the line price as already containing its taxes."""
        return bool(taxes) and all(tax._is_price_included(self.document_tax_mode) for tax in taxes)

    def _timbro_item_name(self, line):
        """Return the e-CF item name: the product as the invoice labels it, without its internal reference.

        Odoo keeps the sales or purchase description and the chosen options in the line's own text, so that text
        names only a line without a product. The internal reference goes in the item codes.
        """
        if not line.product_id:
            return line.name
        return line.product_id.with_context(lang=self._get_lang(), display_default_code=False).display_name

    def _timbro_purchase_price(self, line, taxes):
        """Return the purchase unit price and discount; a price that includes its tax is sent net and discounted.

        Purchase documents cannot say that a price includes its tax.
        """
        if self._timbro_price_includes_tax(taxes):
            total_excluded = self._timbro_tax_totals(line)["total_excluded"]
            return {"unit_price": net_unit_price_from_total(total_excluded, line.quantity, line.currency_id.rounding)}
        return {"unit_price": line.price_unit, "discount": line.discount}

    def _timbro_cash_rounding(self):
        """Return the cash-rounding amounts Odoo adds to the untaxed amount and to the tax."""
        rounding = {"untaxed": 0.0, "tax": 0.0}
        for line in self.line_ids.filtered(lambda candidate: candidate.display_type == "rounding"):
            rounding["tax" if line.tax_repartition_line_id else "untaxed"] += self.direction_sign * line.amount_currency
        return {kind: self.currency_id.round(amount) for kind, amount in rounding.items()}

    def _timbro_line_withholdings(self, line):
        """Return the ITBIS and ISR that `line` withholds, booked on the bill or withheld at its payment."""
        itbis_withheld, income_tax_withheld, _isr_types = self._timbro_line_withholding_breakdown(line)
        return itbis_withheld, income_tax_withheld

    def _timbro_line_withholding_breakdown(self, line):
        """Return ITBIS withheld, ISR withheld, and normalized ISR type codes for `line`."""
        AccountTax = self.env["account.tax"]
        base_line = AccountTax._prepare_base_line_for_taxes_computation(
            line, price_unit=line.price_unit, quantity=line.quantity, calculate_withholding_taxes=True
        )
        AccountTax._add_tax_details_in_base_line(base_line, self.company_id)
        AccountTax._round_base_lines_tax_details([base_line], self.company_id)
        kinds = {
            "itbis_withholding": "itbis",
            "isr_withholding": "income_tax",
        }
        withheld = {"itbis": 0.0, "income_tax": 0.0}
        isr_types = set()
        for tax_data in base_line["tax_details"]["taxes_data"]:
            tax = tax_data["tax"]
            if kind := kinds.get(tax._l10n_do_fiscal_withholding_kind()):
                withheld[kind] -= tax_data["tax_amount_currency"]
                if (
                    kind == "income_tax"
                    and tax.l10n_do_isr_type
                    and not line.currency_id.is_zero(tax_data["tax_amount_currency"])
                ):
                    if code := normalize_isr_type_code(tax.l10n_do_isr_type):
                        isr_types.add(code)
        return withheld["itbis"], withheld["income_tax"], sorted(isr_types)

    def _timbro_invoiced_itbis(self):
        """Return the ITBIS booked on the move's tax lines."""
        return self.currency_id.round(
            sum(
                self.direction_sign * tax_line.amount_currency
                for tax_line in self.line_ids.filtered(lambda line: line.display_type == "tax")
                if DO_INDICATOR_TO_TREATMENT.get(tax_line.tax_line_id.l10n_do_invoicing_indicator)
                in {"itbis_18", "itbis_16"}
            )
        )

    def _timbro_withheld_totals(self):
        """Return the ITBIS and ISR withheld as booked on the move's tax lines."""
        totals = {"itbis": 0.0, "income_tax": 0.0}
        kinds = {"itbis_withholding": "itbis", "isr_withholding": "income_tax"}
        for tax_line in self.line_ids.filtered(lambda line: line.display_type == "tax"):
            if self._timbro_bill_withholdings(tax_line.tax_line_id):
                totals[kinds[tax_line.tax_line_id._l10n_do_fiscal_withholding_kind()]] -= (
                    self.direction_sign * tax_line.amount_currency
                )
        return {kind: self.currency_id.round(amount) for kind, amount in totals.items()}

    def _timbro_bill_withholdings(self, taxes):
        """Return the withholdings among `taxes` that the bill itself books, rather than its payment."""
        return taxes.filtered(lambda tax: bool(tax._l10n_do_fiscal_withholding_kind()) and not tax.is_withholding_tax)

    def _timbro_assert_quantity(self, line):
        if line.quantity <= 0:
            raise MappingError(
                "invalid_quantity",
                _lt("The line quantity must be greater than zero"),
                _lt("Correct the quantity and try again."),
            )

    def _timbro_tax_totals(self, line, taxes=None):
        """Return Odoo's discounted tax calculation for one invoice line."""
        self._timbro_assert_quantity(line)
        discounted_unit = line.price_unit * (1 - line.discount / 100)
        return (taxes if taxes is not None else line.tax_ids).compute_all(
            discounted_unit,
            currency=line.currency_id,
            quantity=line.quantity,
            product=line.product_id,
            partner=self.partner_id,
            is_refund=self.is_refund(),
            document_tax_mode=self.document_tax_mode,
        )

    def _timbro_issue_request(self, *, reconcile_totals=True):
        self.ensure_one()
        snapshot = self._timbro_snapshot()
        if reconcile_totals and snapshot["document_type"] in TOTALS_CHECKED_DOCUMENT_TYPES:
            check_fiscal_totals(snapshot)
        return build_issue_request(snapshot)

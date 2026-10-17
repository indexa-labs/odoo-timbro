# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later
# `_lt` only marks text for extraction; the Odoo layer translates it with `env._` (see `mapping_error_text`).
# pylint: disable=prefer-env-translation
import re
from decimal import Decimal

from odoo import fields, models
from odoo.addons.l10n_do_fiscal.models.account_tax import (
    DO_BASE_TAX_CLASSIFICATIONS,
    DO_WITHHOLDING_CLASSIFICATIONS,
)

from ..mapping import (
    TOTALS_CHECKED_DOCUMENT_TYPES,
    MappingError,
    allocate_cumulatively,
    build_issue_request,
    check_fiscal_totals,
    check_unit_price_precision,
    discounted_unit_price,
    exact_unit_price,
    net_unit_price_from_total,
)
from ..mapping.errors import _lt

# The DGII refuses a free (3) TipoPago on the documents that give fiscal credit.
FISCAL_CREDIT_DOCUMENT_CODES = frozenset({"31", "33", "34", "45"})


# The DGII caps an e-CF item name at 80 characters and accepts one buyer email.
ITEM_DESCRIPTION_MAX = 80
EMAIL_RE = re.compile(r"^[^@\s;,]+@[^@\s;,]+\.[^@\s;,]+$")


def _item_description(text):
    """The first line of an invoice line's label, cut at a word to fit the e-CF item name."""
    first = (text or "").strip().splitlines()[0].strip() if (text or "").strip() else ""
    if len(first) <= ITEM_DESCRIPTION_MAX:
        return first
    cut = first[: ITEM_DESCRIPTION_MAX - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{cut}…"


def _single_email(value):
    """The first well-formed address of an email field that may list several."""
    for candidate in re.split(r"[;,\s]+", value or ""):
        if len(candidate) <= 80 and EMAIL_RE.match(candidate):
            return candidate
    return None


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
        # The e-CF's buyer email and address are optional and capped by the DGII; one that does not fit is
        # left out rather than blocking the invoice.
        email = _single_email(partner.email)
        if email:
            buyer["email"] = email
        address = ", ".join(
            part.strip() for part in (partner.street, partner.street2, partner.city) if part and part.strip()
        )
        if address and len(address) <= 100:
            buyer["address"] = address
        return buyer

    def _timbro_purchase_snapshot(self):
        """Map Community account.move seams for E41, E43, and E47 workflows."""
        document_type = self._l10n_do_document_code()
        lines = []
        weights = {"itbis": [], "income_tax": []}
        for line in self.invoice_line_ids.filtered(lambda candidate: candidate.display_type == "product"):
            taxes = line.tax_ids.flatten_taxes_hierarchy()
            # A withholding at payment books nothing on the bill, so it is neither a base tax nor withheld here.
            base_taxes = taxes.filtered(
                lambda tax: tax.l10n_do_tax_classification not in DO_WITHHOLDING_CLASSIFICATIONS
            )
            withholding_taxes = self._timbro_bill_withholdings(taxes)
            if len(base_taxes) > 1 or (
                base_taxes and base_taxes.l10n_do_tax_classification not in DO_BASE_TAX_CLASSIFICATIONS
            ):
                raise MappingError(
                    "tax_treatment_missing",
                    _lt("The line “%(name)s” needs one ITBIS, zero-rated, or exempt tax, besides its withholdings"),
                    _lt("Open it in Invoicing › Configuration › Taxes, choose its DGII classification, and try again."),
                    name=line.name,
                )
            treatment = base_taxes.l10n_do_tax_classification or "exempt"
            computed = self._timbro_tax_totals(line)
            itbis_withheld = -self._timbro_tax_amount(
                computed,
                withholding_taxes.filtered(lambda tax: tax.l10n_do_tax_classification == "itbis_withholding"),
            )
            income_tax_withheld = -self._timbro_tax_amount(
                computed,
                withholding_taxes.filtered(lambda tax: tax.l10n_do_tax_classification == "isr_withholding"),
            )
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
                    name=line.name,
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
                    "description": _item_description(line.name or line.product_id.display_name),
                    "item_codes": (
                        [{"type_code": "Interna", "code": line.product_id.default_code}]
                        if line.product_id and line.product_id.default_code
                        else []
                    ),
                    "item_kind": "service" if line.product_id.type == "service" else "good",
                    "measurement_unit": line.product_uom_id.l10n_do_unit_code,
                    "quantity": line.quantity,
                    "unit_price": self._timbro_purchase_unit_price(line, base_taxes, computed),
                    "tax_treatment": treatment,
                }
            )
        withheld = self._timbro_withheld_totals()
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
                    "(R293-11)”, or the “10% Serv.” group."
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
        exchange_rate = None
        if currency != "DOP":
            if self.company_currency_id.name != "DOP":
                raise MappingError(
                    "company_currency_unsupported",
                    _lt("Timbro needs your company's currency to be the Dominican peso (DOP)"),
                    _lt("Change the company currency to DOP and try again."),
                )
            exchange_rate = self.currency_id._get_conversion_rate(
                self.currency_id,
                self.company_currency_id,
                self.company_id,
                self.invoice_date or fields.Date.context_today(self),
            )
        return {
            "source_id": self._timbro_source_identity(),
            "source_version": self.timbro_source_version or "v1",
            "document_type": document_type,
            "currency": currency,
            "exchange_rate": exchange_rate,
            "internal_invoice_number": self.name,
            "internal_order_number": self.id,
            "amount_untaxed": self.currency_id.round(self.amount_untaxed - rounding["untaxed"]),
            "amount_tax": self.currency_id.round(
                self.amount_tax - rounding["tax"] + withheld["itbis"] + withheld["income_tax"]
            ),
            "amount_total": self.currency_id.round(
                self.amount_total - rounding["untaxed"] - rounding["tax"] + withheld["itbis"] + withheld["income_tax"]
            ),
            "lines": lines,
            "payment_type": payment_type,
            "payment_due": payment_due,
            "supplier": {
                "identity_number": self.partner_id.vat,
                "legal_name": self.partner_id.name,
                "email": self.partner_id.email,
                "address": self.partner_id.contact_address or self.partner_id.street,
                "municipality_code": self.partner_id.l10n_do_municipality_code,
                "province_code": self.partner_id.l10n_do_province_code,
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
        while move and move.id not in seen and move._l10n_do_document_code() in self._timbro_adjustment_document_codes:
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

    def _timbro_snapshot(self):
        self.ensure_one()
        document_type = self._l10n_do_document_code()
        if document_type not in self._timbro_supported_document_codes:
            raise MappingError(
                "document_type_missing",
                _lt("The invoice has no electronic document type"),
                _lt("Choose the document type (E31 to E47) and try again."),
            )
        if document_type in {"41", "43", "47"}:
            return self._timbro_purchase_snapshot()
        buyer = self._timbro_buyer_snapshot(self.partner_id)
        if document_type == "44" and "identity_kind" not in buyer:
            buyer["identity_kind"] = "domestic"
        invoice_lines = self._timbro_invoice_lines()
        lines = []
        non_billable_net = 0
        non_billable_total = 0
        sign = -1 if self.move_type in ("out_refund", "in_refund") else 1
        for line in invoice_lines:
            additional_taxes = line.tax_ids.filtered(
                lambda tax: tax.l10n_do_tax_classification in {"legal_tip", "special_regime_additional"}
            )
            legal_taxes = additional_taxes.filtered(lambda tax: tax.l10n_do_tax_classification == "legal_tip")
            special_regime_taxes = additional_taxes - legal_taxes
            if legal_taxes and document_type == "44":
                raise MappingError(
                    "special_regime_additional_tax_ambiguous",
                    _lt(
                        "On a Comprobante para Regímenes Especiales (E44), the legal tip must carry its "
                        "additional tax code"
                    ),
                    _lt("Choose the line's additional tax code and try again."),
                )
            if document_type != "44" and special_regime_taxes:
                raise MappingError(
                    "additional_tax_unsupported",
                    _lt(
                        "Special regime additional tax codes are used only on the Comprobante para "
                        "Regímenes Especiales (E44)"
                    ),
                    _lt("Remove that code from the line and try again."),
                )
            if len(legal_taxes) > 1:
                raise MappingError(
                    "additional_tax_unsupported",
                    _lt("A line has more than one legal tip"),
                    _lt("Keep a single legal tip per line and try again."),
                )
            sale_withholdings = line.tax_ids.flatten_taxes_hierarchy().filtered(
                lambda tax: tax.l10n_do_tax_classification in DO_WITHHOLDING_CLASSIFICATIONS
            )
            if sale_withholdings:
                raise MappingError(
                    "sale_withholding_unsupported",
                    _lt("Withholding taxes on sales are not supported on the e-CF yet"),
                    _lt("Remove “%(tax)s” from the line and try again."),
                    tax=sale_withholdings[0].name,
                )
            base_taxes = line.tax_ids - additional_taxes
            treatments = base_taxes.mapped("l10n_do_tax_classification")
            treatment = treatments[0] if len(treatments) == 1 and treatments[0] in DO_BASE_TAX_CLASSIFICATIONS else None
            legal_tip = legal_taxes[:1]
            if legal_tip:
                if self.currency_id.name != "DOP":
                    raise MappingError(
                        "legal_tip_foreign_currency",
                        _lt("The legal tip is allowed only on invoices in Dominican pesos"),
                        _lt("Use DOP or remove the legal tip and try again."),
                    )
                if len(base_taxes) != 1 or treatments[0] not in {"itbis_18", "itbis_16", "zero_rated", "exempt"}:
                    raise MappingError(
                        "legal_tip_base_unsupported",
                        _lt("The legal tip needs a line with a single base tax"),
                        _lt(
                            "Use a single base tax on the line (ITBIS 18%, ITBIS 16%, zero rate, or "
                            "exempt) plus the 10% legal tip, and try again."
                        ),
                    )
                legal_tax = legal_tip[0]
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
            additional_codes = special_regime_taxes.mapped("l10n_do_special_regime_additional_code")
            if len(additional_codes) > 2:
                raise MappingError(
                    "special_regime_additional_tax_invalid",
                    _lt(
                        "A line of the Comprobante para Regímenes Especiales (E44) allows up to two "
                        "additional tax codes"
                    ),
                    _lt("Keep one or two codes on the line and try again."),
                )
            self._timbro_assert_quantity(line)
            unit_price, exact_price = discounted_unit_price(line.price_unit, line.discount)
            lines.append(
                {
                    "source_line_id": line.id,
                    "description": _item_description(line.name or line.product_id.display_name),
                    "item_codes": (
                        [{"type_code": "Interna", "code": line.product_id.default_code}]
                        if line.product_id and line.product_id.default_code
                        else []
                    ),
                    "item_kind": "service" if line.product_id.type == "service" else "good",
                    "quantity": line.quantity,
                    "unit_price": unit_price,
                    "exact_unit_price": exact_price,
                    "tax_included": treatment in {"itbis_18", "itbis_16"}
                    and self._timbro_price_includes_tax(base_taxes),
                    "tax_treatment": treatment,
                    "additional_tax": "legal_tip" if legal_tip else None,
                    "additional_tax_codes": additional_codes,
                    "measurement_unit": line.product_uom_id.l10n_do_unit_code,
                }
            )
        affected_move = self.debit_origin_id or self.reversed_entry_id
        affected_invoice_id = None
        external_original = None
        original_source_id = None
        original_source_version = None
        affected_document_type = None
        affected_government_entity_kind = None
        affected_government_authority_reference = None
        if document_type in self._timbro_adjustment_document_codes:
            if affected_move.timbro_invoice_status == "imported":
                # Issued before Timbro: the note names the original by its e-NCF and date.
                external_original = {
                    "fiscal_number": affected_move.timbro_fiscal_number,
                    "issued_on": affected_move.invoice_date,
                    "total": abs(affected_move.amount_total_signed),
                }
            elif not affected_move or affected_move.timbro_invoice_status not in {
                "accepted",
                "accepted_with_findings",
            }:
                raise MappingError(
                    "affected_invoice_not_accepted",
                    _lt("The note is not linked to an invoice accepted by Timbro"),
                    _lt("Confirm the original invoice, wait for it to be accepted, and try again."),
                )
            affected_invoice_id = affected_move.timbro_invoice_id or None
            family_move = self._timbro_affected_family_move(affected_move)
            original_source_id = family_move.timbro_source_id
            original_source_version = family_move.timbro_source_version
            affected_document_type = family_move._l10n_do_document_code() if family_move else None
            if affected_document_type not in {"31", "32", "44", "45", "46"}:
                raise MappingError(
                    "affected_document_family_unsupported",
                    _lt("The original invoice is not a sales invoice that can be corrected"),
                    _lt("Link the note to an accepted invoice (E31, E32, E44, E45, or E46) and try again."),
                )
            buyer = self._timbro_buyer_snapshot(family_move.partner_id)
            # E44 distinguishes a foreign diplomat on the original document.
            # E33/E34 use the common foreign-buyer shape while retaining the
            # accepted original operation as their authoritative reference.
            if buyer.get("identity_kind") == "foreign_diplomat":
                buyer["identity_kind"] = "foreign"
            if affected_document_type == "45":
                affected_government_entity_kind = family_move.l10n_do_government_entity_kind
                affected_government_authority_reference = family_move.l10n_do_government_authority_reference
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
                        "On a Factura Gubernamental (E45), the customer reference is the purchase order number and "
                        "allows up to 20 characters"
                    ),
                    _lt("Shorten the customer reference and try again."),
                )
            buyer["purchase_order_number"] = purchase_order_number
        currency = self.currency_id.name
        exchange_rate = None
        if currency != "DOP":
            if self.company_currency_id.name != "DOP":
                raise MappingError(
                    "company_currency_unsupported",
                    _lt("Timbro needs your company's currency to be the Dominican peso (DOP)"),
                    _lt("Change the company currency to DOP and try again."),
                )
            exchange_rate = self.currency_id._get_conversion_rate(
                self.currency_id,
                self.company_currency_id,
                self.company_id,
                self.invoice_date or fields.Date.context_today(self),
            )
        rounding = self._timbro_cash_rounding()
        payment_type, payment_due = self._timbro_payment_terms()
        snapshot = {
            "source_id": self._timbro_source_identity(),
            "source_version": self.timbro_source_version or "v1",
            "document_type": document_type,
            "currency": currency,
            "exchange_rate": exchange_rate,
            "buyer": buyer,
            "internal_invoice_number": self.name,
            "internal_order_number": self.id,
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
            "original_source_id": original_source_id,
            "original_source_version": original_source_version,
            "affected_document_type": affected_document_type,
            "affected_government_entity_kind": affected_government_entity_kind,
            "affected_government_authority_reference": affected_government_authority_reference,
            "adjustment_correction": self.l10n_do_adjustment_correction,
            "adjustment_reason": self.l10n_do_adjustment_reason,
            "issued_on": self.invoice_date,
            "signed_at": fields.Datetime.now(),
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
        return snapshot

    def _timbro_payment_terms(self):
        """Return the DGII TipoPago and, for credit, its due date.

        A document with nothing to pay is free (3) where the DGII allows it, one due after its date is on credit (2),
        and any other is cash (1).
        """
        if self._l10n_do_document_code() not in FISCAL_CREDIT_DOCUMENT_CODES and self.currency_id.is_zero(
            self.amount_total
        ):
            return "3", None
        if self.invoice_date_due and self.invoice_date_due > (self.invoice_date or fields.Date.context_today(self)):
            return "2", self.invoice_date_due
        return "1", None

    def _timbro_price_includes_tax(self, taxes):
        """Return whether Odoo reads the line price as already containing its taxes."""
        return bool(taxes) and all(tax._is_price_included(self.document_tax_mode) for tax in taxes)

    def _timbro_purchase_unit_price(self, line, taxes, computed):
        """Return the purchase unit price; a price that includes its tax is sent net because purchases cannot say so."""
        if self._timbro_price_includes_tax(taxes):
            return net_unit_price_from_total(computed["total_excluded"], line.quantity, line.currency_id.rounding)
        return exact_unit_price(line.price_unit, line.discount, line.name or line.product_id.display_name)

    def _timbro_cash_rounding(self):
        """Return the cash-rounding amounts Odoo adds to the untaxed amount and to the tax."""
        rounding = {"untaxed": 0.0, "tax": 0.0}
        for line in self.line_ids.filtered(lambda candidate: candidate.display_type == "rounding"):
            rounding["tax" if line.tax_repartition_line_id else "untaxed"] += self.direction_sign * line.amount_currency
        return {kind: self.currency_id.round(amount) for kind, amount in rounding.items()}

    def _timbro_tax_amount(self, computed, taxes):
        """Sum Odoo's unrounded per-line amounts for the given (flattened) taxes."""
        return sum(tax["amount"] for tax in computed["taxes"] if tax["id"] in taxes.ids)

    def _timbro_invoiced_itbis(self):
        """Return the ITBIS booked on the move's tax lines."""
        return self.currency_id.round(
            sum(
                self.direction_sign * tax_line.amount_currency
                for tax_line in self.line_ids.filtered(lambda line: line.display_type == "tax")
                if tax_line.tax_line_id.l10n_do_tax_classification in {"itbis_18", "itbis_16"}
            )
        )

    def _timbro_withheld_totals(self):
        """Return the ITBIS and ISR withheld as booked on the move's tax lines."""
        totals = {"itbis": 0.0, "income_tax": 0.0}
        kinds = {"itbis_withholding": "itbis", "isr_withholding": "income_tax"}
        for tax_line in self.line_ids.filtered(lambda line: line.display_type == "tax"):
            if self._timbro_bill_withholdings(tax_line.tax_line_id):
                totals[kinds[tax_line.tax_line_id.l10n_do_tax_classification]] -= (
                    self.direction_sign * tax_line.amount_currency
                )
        return {kind: self.currency_id.round(amount) for kind, amount in totals.items()}

    def _timbro_bill_withholdings(self, taxes):
        """Return the withholdings among `taxes` that the bill itself books, rather than its payment."""
        return taxes.filtered(
            lambda tax: (
                tax.l10n_do_tax_classification in {"itbis_withholding", "isr_withholding"}
                and not tax.is_withholding_tax
            )
        )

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
            is_refund=self.move_type in ("out_refund", "in_refund"),
            document_tax_mode=self.document_tax_mode,
        )

    def _timbro_issue_request(self, *, reconcile_totals=True):
        self.ensure_one()
        snapshot = self._timbro_snapshot()
        if reconcile_totals:
            if snapshot["document_type"] in TOTALS_CHECKED_DOCUMENT_TYPES:
                check_fiscal_totals(snapshot)
            else:
                check_unit_price_precision(snapshot)
        return build_issue_request(snapshot)

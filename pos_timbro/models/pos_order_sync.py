# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.addons.l10n_do_fiscal.models.account_tax import DO_BASE_TAX_CLASSIFICATIONS
from odoo.exceptions import AccessError, UserError, ValidationError

from .pos_config import ORDINARY_DOCUMENT_CODES

GOVERNMENT_ENTITY_KINDS = frozenset(
    {
        "central_government",
        "decentralized_or_autonomous",
        "social_security",
        "other_noncommercial_government",
    }
)
SPECIAL_REGIME_BASIS_KINDS = frozenset({"special_law", "ratified_contract", "ratified_agreement"})
EXPORTER_KINDS = frozenset({"national_exporter", "free_zone_business"})
ELIGIBILITY_FIELDS = {
    "44": ("l10n_do_special_regime_basis_kind", "l10n_do_special_regime_authority_reference"),
    "45": ("l10n_do_government_entity_kind", "l10n_do_government_authority_reference"),
    "46": ("l10n_do_exporter_kind", "l10n_do_export_authority_reference"),
}
REQUIRED_LINE_TREATMENTS = {"44": "exempt", "46": "zero_rated"}
FOREIGN_IDENTIFIER_MAX_LENGTH = 20


def _document_code_for_partner(partner):
    return partner._l10n_do_document_prefixes("e")[0][1:]


def _is_explicit_reference(value):
    return isinstance(value, str) and bool(value.strip())


def _has_foreign_identifier(partner):
    return (
        partner._l10n_do_is_foreign_buyer() and bool(partner.vat) and len(partner.vat) <= FOREIGN_IDENTIFIER_MAX_LENGTH
    )


def _special_regime_issue(partner, basis_kind, authority_reference):
    buyer_kind = partner._timbro_special_regime_buyer_kind()
    if not buyer_kind:
        return partner.env._(
            "A Comprobante para Regímenes Especiales (E44) needs a customer marked as a special regime buyer."
        )
    if buyer_kind == "domestic" and not partner._l10n_do_valid_domestic_tax_id():
        return partner.env._(
            "A Comprobante para Regímenes Especiales (E44) needs the RNC or cédula of the Dominican taxpayer."
        )
    if buyer_kind == "foreign_diplomat" and not _has_foreign_identifier(partner):
        return partner.env._(
            "A Comprobante para Regímenes Especiales (E44) for a diplomat needs a customer with a foreign identity and "
            "their identification."
        )
    if basis_kind not in SPECIAL_REGIME_BASIS_KINDS or not _is_explicit_reference(authority_reference):
        return partner.env._(
            "For a Comprobante para Regímenes Especiales (E44), choose the legal basis and enter the authority "
            "reference."
        )
    return False


def _export_issue(partner, exporter_kind, authority_reference):
    if not _has_foreign_identifier(partner):
        return partner.env._(
            "A Comprobante para Exportaciones (E46) needs a customer abroad with their identification."
        )
    if exporter_kind not in EXPORTER_KINDS or not _is_explicit_reference(authority_reference):
        return partner.env._(
            "For a Comprobante para Exportaciones (E46), choose the exporter classification and enter the authority "
            "reference."
        )
    return False


def _line_taxes_fit(taxes, code):
    base_taxes = taxes.filtered(lambda tax: tax.l10n_do_tax_classification in DO_BASE_TAX_CLASSIFICATIONS)
    additional_taxes = taxes - base_taxes
    if base_taxes.mapped("l10n_do_tax_classification") != [REQUIRED_LINE_TREATMENTS[code]]:
        return False
    if code == "44":
        return all(tax.l10n_do_tax_classification == "special_regime_additional" for tax in additional_taxes)
    return not additional_taxes


class PosOrder(models.Model):
    _inherit = "pos.order"

    @api.model
    def _timbro_payment_values(self, order, session, config):
        allowed_methods = session.payment_method_ids & config.payment_method_ids
        for command in order.get("payment_ids", []):
            if len(command) < 3 or command[0] not in (0, 1):
                continue
            payment_method_id = command[2].get("payment_method_id")
            payment_method = self.env["pos.payment.method"].browse(payment_method_id).exists()
            if not payment_method:
                raise ValidationError(self.env._("The order's payment method does not exist."))
            if payment_method.company_id != config.company_id or payment_method not in allowed_methods:
                raise ValidationError(
                    self.env._(
                        "The payment method does not belong to the session or configuration of this point of sale."
                    )
                )

    @api.model
    def _timbro_authoritative_session(self, order):
        session = self.env["pos.session"].browse(order.get("session_id") or 0).exists()
        if not session:
            raise ValidationError(self.env._("The order's POS session does not exist."))
        client_config_id = order.get("config_id")
        if client_config_id and int(client_config_id) != session.config_id.id:
            raise ValidationError(self.env._("The submitted POS configuration does not match the POS session."))
        client_company_id = order.get("company_id")
        if client_company_id and int(client_company_id) != session.company_id.id:
            raise AccessError(self.env._("The submitted company does not match the POS session."))
        return session, session.config_id

    @api.model
    def _timbro_prepare_order(self, order):
        session, config = self._timbro_authoritative_session(order)
        order["company_id"] = session.company_id.id
        if session.l10n_do_pos_fiscal_family != "e":
            return order
        refund_candidate = bool(order.get("is_refund")) or any(
            line[0] in (0, 1) and line[2].get("refunded_orderline_id")
            for line in order.get("lines", [])
            if len(line) > 2
        )
        self._timbro_payment_values(order, session, config)
        self._l10n_do_pos_ensure_buyer(order, config.company_id)
        partner = self.env["res.partner"].browse(order["partner_id"])
        if partner.company_id and partner.company_id != config.company_id:
            raise ValidationError(self.env._("The order's buyer does not belong to the company of the point of sale."))
        if refund_candidate:
            # The return's credit note (E34) follows the refunded invoice; it takes no ordinary type.
            order["is_refund"] = True
            if order.get("l10n_do_document_code"):
                raise ValidationError(
                    self.env._("You cannot choose a sales invoice type for a return from the point of sale.")
                )
            self._timbro_clear_other_eligibility(order, None)
            return order
        code = order.get("l10n_do_document_code") or _document_code_for_partner(partner)
        if code not in ORDINARY_DOCUMENT_CODES:
            raise ValidationError(self.env._("This invoice type is not available for sales at the point of sale."))
        self._timbro_clear_other_eligibility(order, code)
        rnc = partner._l10n_do_valid_domestic_tax_id()
        if code in {"31", "45"} and not rnc:
            raise ValidationError(
                self.env._(
                    "This document type needs a customer with a valid RNC or cédula (%(document)s).",
                    document=self.env["l10n_latam.document.type"]._timbro_for_code(code).name,
                )
            )
        if code == "45":
            buyer_entity_kind, buyer_reference = partner._l10n_do_government_eligibility()
            order["l10n_do_government_entity_kind"] = order.get("l10n_do_government_entity_kind") or buyer_entity_kind
            if not _is_explicit_reference(order.get("l10n_do_government_authority_reference")):
                order["l10n_do_government_authority_reference"] = buyer_reference
        if code == "45" and (
            order.get("l10n_do_government_entity_kind") not in GOVERNMENT_ENTITY_KINDS
            or not isinstance(order.get("l10n_do_government_authority_reference"), str)
            or not order["l10n_do_government_authority_reference"].strip()
        ):
            raise ValidationError(
                self.env._(
                    "A Comprobante Gubernamental (E45) needs the type of government entity and the authority reference "
                    "before collecting payment."
                )
            )
        issue = self._timbro_eligibility_issue(code, partner, order)
        if issue:
            raise ValidationError(issue)
        order["l10n_do_document_code"] = code
        return order

    @api.model
    def _timbro_clear_other_eligibility(self, order, code):
        for field_code, field_names in ELIGIBILITY_FIELDS.items():
            if field_code != code:
                for field_name in field_names:
                    order[field_name] = False

    @api.model
    def _timbro_eligibility_issue(self, code, partner, values):
        if code == "44":
            return _special_regime_issue(
                partner,
                values.get("l10n_do_special_regime_basis_kind"),
                values.get("l10n_do_special_regime_authority_reference"),
            )
        if code == "46":
            return _export_issue(
                partner,
                values.get("l10n_do_exporter_kind"),
                values.get("l10n_do_export_authority_reference"),
            )
        return False

    def _timbro_line_tax_issue(self):
        self.ensure_one()
        code = self.l10n_do_document_code
        if code not in REQUIRED_LINE_TREATMENTS:
            return False
        if all(_line_taxes_fit(line.tax_ids_after_fiscal_position, code) for line in self.lines):
            return False
        if code == "44":
            return self.env._("A Comprobante para Regímenes Especiales (E44) needs an exempt tax on every line.")
        return self.env._(
            "A Comprobante para Exportaciones (E46) needs zero-rated ITBIS on every line, with no additional taxes."
        )

    def _timbro_validate_persisted_payment_methods(self):
        for order in self:
            session = order.session_id
            allowed_methods = session.payment_method_ids & order.config_id.payment_method_ids
            for payment in order.payment_ids:
                method = payment.payment_method_id
                if method.company_id != order.company_id or method not in allowed_methods:
                    raise ValidationError(
                        self.env._(
                            "The saved payment method does not belong to the session or configuration "
                            "of this point of sale."
                        )
                    )

    def _timbro_validate_persisted_order(self):
        for order in self.filtered(lambda record: record.l10n_do_pos_fiscal_family == "e"):
            order._compute_prices()
            if not order._is_pos_order_paid():
                raise UserError(self.env._("The POS order is not fully paid after its totals were recalculated."))
            config = order.config_id
            partner = order.partner_id
            if not partner or (partner.company_id and partner.company_id != order.company_id):
                raise ValidationError(self.env._("The POS order has no valid buyer for its company."))
            if order.is_refund:
                original = order.refunded_order_id
                invoice_accepted = bool(
                    original
                    and original.account_move
                    and original.account_move.state == "posted"
                    and original.account_move.timbro_invoice_status in {"accepted", "accepted_with_findings"}
                    and original._timbro_has_accepted_fiscal_identity()
                )
                if not invoice_accepted:
                    raise ValidationError(
                        self.env._(
                            "The return from the point of sale requires an original sale with an accepted invoice."
                        )
                    )
                if order.amount_total >= 0 or not order.lines.filtered("refunded_orderline_id"):
                    raise ValidationError(
                        self.env._(
                            "The return from the point of sale must have lines linked to the original sale and a "
                            "negative total."
                        )
                    )
                order._timbro_validate_persisted_payment_methods()
                continue
            anonymous_partner = config.company_id.l10n_do_final_consumer_partner_id
            if not anonymous_partner or anonymous_partner.vat:
                raise ValidationError(self.env._("The anonymous final consumer must exist and have no tax ID."))
            if order.l10n_do_document_code not in ORDINARY_DOCUMENT_CODES:
                raise ValidationError(self.env._("The point of sale order has no valid sales invoice type."))
            if order.l10n_do_document_code in {"31", "45"} and not partner._l10n_do_valid_domestic_tax_id():
                raise ValidationError(
                    self.env._(
                        "This document type needs a customer with a valid RNC or cédula (%(document)s).",
                        document=order.env["l10n_latam.document.type"]
                        ._timbro_for_code(order.l10n_do_document_code)
                        .name,
                    )
                )
            if (
                order.l10n_do_document_code == "32"
                and not (partner._l10n_do_valid_domestic_tax_id() or _has_foreign_identifier(partner))
                and order._timbro_requires_consumer_identity()
            ):
                raise ValidationError(
                    self.env._("For sales of RD$ 250,000.00 or more, add the customer's RNC or cédula.")
                )
            if order.l10n_do_document_code == "45" and (
                order.l10n_do_government_entity_kind not in GOVERNMENT_ENTITY_KINDS
                or not isinstance(order.l10n_do_government_authority_reference, str)
                or not order.l10n_do_government_authority_reference.strip()
            ):
                raise ValidationError(
                    self.env._(
                        "A Comprobante Gubernamental (E45) needs the type of government entity and the authority "
                        "reference."
                    )
                )
            issue = (
                order._timbro_eligibility_issue(
                    order.l10n_do_document_code,
                    partner,
                    {
                        field_name: order[field_name]
                        for field_names in ELIGIBILITY_FIELDS.values()
                        for field_name in field_names
                    },
                )
                or order._timbro_line_tax_issue()
            )
            if issue:
                raise ValidationError(issue)
            order._timbro_validate_persisted_payment_methods()

    @api.model
    def _process_order(self, order, existing_order):
        order = self._timbro_prepare_order(order)
        return super()._process_order(order, existing_order)

    def process_saved_payments(self, order, existing_order):
        if existing_order.l10n_do_pos_fiscal_family == "e" and existing_order.is_singly_invoiced:
            currency = existing_order.currency_id
            if currency.compare_amounts(order.get("amount_total", 0.0), existing_order.amount_total) or (
                currency.compare_amounts(order.get("amount_paid", 0.0), existing_order.amount_paid)
            ):
                raise UserError(self.env._("This sale's invoice was already issued. Record the tip on a new sale."))
            return
        super().process_saved_payments(order, existing_order)

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import re
from decimal import Decimal

from odoo import api, models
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
DOMESTIC_TAX_ID_RE = re.compile(r"[0-9]{9}(?:[0-9]{2})?")
FOREIGN_IDENTIFIER_MAX_LENGTH = 20


def _document_code_for_partner(partner):
    return "31" if partner._timbro_has_domestic_tax_id() else "32"


def _is_explicit_reference(value):
    return isinstance(value, str) and bool(value.strip())


def _has_foreign_identifier(partner):
    return (
        partner._timbro_is_foreign_buyer() and bool(partner.vat) and len(partner.vat) <= FOREIGN_IDENTIFIER_MAX_LENGTH
    )


def _special_regime_issue(partner, basis_kind, authority_reference):
    buyer_kind = partner.commercial_partner_id.l10n_do_e44_buyer_kind
    if not buyer_kind:
        return partner.env._("El tipo E44 requiere un cliente marcado como comprador de regímenes especiales.")
    if buyer_kind == "domestic" and not (
        partner._timbro_has_domestic_tax_id() and DOMESTIC_TAX_ID_RE.fullmatch(_normalized_domestic_tax_id(partner.vat))
    ):
        return partner.env._("El tipo E44 para un contribuyente dominicano requiere su RNC o cédula.")
    if buyer_kind == "foreign_diplomat" and not _has_foreign_identifier(partner):
        return partner.env._(
            "El tipo E44 para un diplomático requiere un cliente con identidad extranjera y su identificación."
        )
    if basis_kind not in SPECIAL_REGIME_BASIS_KINDS or not _is_explicit_reference(authority_reference):
        return partner.env._("El tipo E44 requiere una base legal y referencia de autoridad explícitas.")
    return False


def _export_issue(partner, exporter_kind, authority_reference):
    if not _has_foreign_identifier(partner):
        return partner.env._("El tipo E46 requiere un cliente del exterior con su identificación.")
    if exporter_kind not in EXPORTER_KINDS or not _is_explicit_reference(authority_reference):
        return partner.env._("El tipo E46 requiere la clasificación de exportador y la referencia de autoridad.")
    return False


def _line_taxes_fit(taxes, code):
    base_taxes = taxes.filtered("l10n_do_fiscal_tax_treatment")
    additional_taxes = taxes - base_taxes
    if base_taxes.mapped("l10n_do_fiscal_tax_treatment") != [REQUIRED_LINE_TREATMENTS[code]]:
        return False
    if code == "44":
        return all(
            tax.l10n_do_special_regime_additional_code and tax.l10n_do_fiscal_additional_tax == "none"
            for tax in additional_taxes
        )
    return not additional_taxes


def _normalized_domestic_tax_id(value):
    return re.sub(r"[- ]", "", str(value or ""))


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
                raise ValidationError(self.env._("El método de pago de la orden POS no existe."))
            if payment_method.company_id != config.company_id or payment_method not in allowed_methods:
                raise ValidationError(
                    self.env._("El método de pago no pertenece a la sesión y configuración POS autoritativas.")
                )

    @api.model
    def _timbro_authoritative_session(self, order):
        session = self.env["pos.session"].browse(order.get("session_id") or 0).exists()
        if not session:
            raise ValidationError(self.env._("La sesión POS de la orden no existe."))
        client_config_id = order.get("config_id")
        if client_config_id and int(client_config_id) != session.config_id.id:
            raise ValidationError(self.env._("La configuración POS enviada no coincide con la sesión POS."))
        client_company_id = order.get("company_id")
        if client_company_id and int(client_company_id) != session.company_id.id:
            raise AccessError(self.env._("La empresa enviada no coincide con la sesión POS."))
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
        anonymous_partner = config.company_id.l10n_do_final_consumer_partner_id
        if not anonymous_partner:
            raise ValidationError(self.env._("Configure el consumidor final anónimo antes de usar este POS."))
        partner_id = order.get("partner_id") or anonymous_partner.id
        partner = self.env["res.partner"].browse(partner_id).exists()
        if not partner or (partner.company_id and partner.company_id != config.company_id):
            raise ValidationError(self.env._("El comprador de la orden POS no pertenece a la empresa del POS."))
        if not order.get("partner_id"):
            order["partner_id"] = anonymous_partner.id
        if anonymous_partner.vat:
            raise ValidationError(self.env._("El consumidor final anónimo no puede tener identificador fiscal."))
        if refund_candidate:
            order["is_refund"] = True
            requested_refund_code = order.get("l10n_do_document_code")
            if requested_refund_code not in (False, None, "", "34"):
                raise ValidationError(
                    self.env._("Una devolución POS nativa no permite elegir un código fiscal ordinario.")
                )
            self._timbro_clear_other_eligibility(order, None)
            refunded_line_ids = [
                command[2].get("refunded_orderline_id")
                for command in order.get("lines", [])
                if len(command) > 2 and command[0] in (0, 1) and command[2].get("refunded_orderline_id")
            ]
            refunded_lines = self.env["pos.order.line"].browse(refunded_line_ids).exists()
            refund_origins = refunded_lines.mapped("order_id")
            if len(refund_origins) == 1:
                original = refund_origins.ensure_one()
                if original._timbro_direct_e32_source_outbox():
                    order["l10n_do_document_code"] = "34"
            if requested_refund_code == "34" and order.get("l10n_do_document_code") != "34":
                raise ValidationError(self.env._("El tipo E34 solo se asigna a una devolución fiscal POS aceptada."))
            order["to_invoice"] = True
            return order
        code = order.get("l10n_do_document_code") or _document_code_for_partner(partner)
        if code not in ORDINARY_DOCUMENT_CODES:
            raise ValidationError(self.env._("El tipo de comprobante POS no está habilitado para este flujo."))
        self._timbro_clear_other_eligibility(order, code)
        if code in {"31", "45"} and not partner._timbro_has_domestic_tax_id():
            raise ValidationError(
                self.env._("El tipo E%(code)s requiere seleccionar un cliente con RNC o cédula.", code=code)
            )
        if code == "45" and (
            order.get("l10n_do_government_entity_kind") not in GOVERNMENT_ENTITY_KINDS
            or not isinstance(order.get("l10n_do_government_authority_reference"), str)
            or not order["l10n_do_government_authority_reference"].strip()
        ):
            raise ValidationError(
                self.env._(
                    "El tipo E45 requiere una clasificación gubernamental y referencia de autoridad "
                    "explícitas antes de cobrar."
                )
            )
        issue = self._timbro_eligibility_issue(code, partner, order)
        if issue:
            raise ValidationError(issue)
        order["l10n_do_document_code"] = code
        has_pay_later = any(
            command[0] in (0, 1)
            and len(command) > 2
            and self.env["pos.payment.method"].browse(command[2].get("payment_method_id")).type == "pay_later"
            for command in order.get("payment_ids", [])
        )
        if code == "32" and not has_pay_later:
            order["to_invoice"] = bool(order.get("to_invoice"))
        else:
            order["to_invoice"] = True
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
            return self.env._("El tipo E44 requiere un impuesto exento en todas las líneas.")
        return self.env._("El tipo E46 requiere ITBIS tasa cero en todas las líneas, sin impuestos adicionales.")

    def _timbro_validate_persisted_payment_methods(self):
        for order in self:
            session = order.session_id
            allowed_methods = session.payment_method_ids & order.config_id.payment_method_ids
            for payment in order.payment_ids:
                method = payment.payment_method_id
                if method.company_id != order.company_id or method not in allowed_methods:
                    raise ValidationError(
                        self.env._(
                            "El método de pago persistido no pertenece a la sesión y configuración POS autoritativas."
                        )
                    )

    def _timbro_validate_persisted_order(self):
        for order in self.filtered(lambda record: record.l10n_do_pos_fiscal_family == "e"):
            order._compute_prices()
            if not order._is_pos_order_paid():
                raise UserError(self.env._("La orden POS no está totalmente pagada después de recalcular sus totales."))
            config = order.config_id
            partner = order.partner_id
            if not partner or (partner.company_id and partner.company_id != order.company_id):
                raise ValidationError(self.env._("La orden POS no tiene un comprador válido para su empresa."))
            if order.is_refund:
                original = order.refunded_order_id
                direct_source = original._timbro_direct_e32_source_outbox() if original else False
                invoice_accepted = bool(
                    original
                    and not direct_source
                    and original.account_move
                    and original.account_move.state == "posted"
                    and original.account_move.timbro_invoice_status in {"accepted", "accepted_with_findings"}
                    and original._timbro_has_accepted_fiscal_identity()
                )
                if not direct_source and not invoice_accepted:
                    raise ValidationError(
                        self.env._("La devolución POS requiere una venta original con operación fiscal aceptada.")
                    )
                if order.amount_total >= 0 or not order.lines.filtered("refunded_orderline_id"):
                    raise ValidationError(
                        self.env._("La devolución POS debe tener líneas nativas enlazadas y un total negativo.")
                    )
                order._timbro_validate_persisted_payment_methods()
                continue
            anonymous_partner = config.company_id.l10n_do_final_consumer_partner_id
            if not anonymous_partner or anonymous_partner.vat:
                raise ValidationError(
                    self.env._("El consumidor final anónimo debe existir y permanecer sin identificador fiscal.")
                )
            if order.l10n_do_document_code not in ORDINARY_DOCUMENT_CODES:
                raise ValidationError(self.env._("La orden POS no tiene un tipo de comprobante ordinario válido."))
            if order.l10n_do_document_code in {"31", "45"} and not partner._timbro_has_domestic_tax_id():
                raise ValidationError(
                    self.env._(
                        "El tipo E%(code)s requiere un comprador identificado.",
                        code=order.l10n_do_document_code,
                    )
                )
            if order.l10n_do_document_code == "32" and not partner.vat and order._timbro_requires_consumer_identity():
                raise ValidationError(
                    self.env._("Para ventas de RD$250,000 o más, agrega el RNC o la cédula del cliente.")
                )
            if order.l10n_do_document_code == "45" and (
                order.l10n_do_government_entity_kind not in GOVERNMENT_ENTITY_KINDS
                or not isinstance(order.l10n_do_government_authority_reference, str)
                or not order.l10n_do_government_authority_reference.strip()
            ):
                raise ValidationError(
                    self.env._(
                        "El tipo E45 requiere una clasificación gubernamental y referencia de autoridad explícitas."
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

    @api.model
    def _timbro_command_ids(self, commands):
        ids = set()
        for command in commands or []:
            if not command:
                continue
            if command[0] == 6:
                ids = set(command[2])
            elif command[0] == 5:
                ids.clear()
            elif command[0] == 4:
                ids.add(command[1])
            elif command[0] == 3:
                ids.discard(command[1])
        return tuple(sorted(ids))

    @api.model
    def _timbro_decimal_signature(self, value):
        number = Decimal(str(value))
        return "0" if not number else format(number.normalize(), "f")

    @api.model
    def _timbro_pos_line_input_signature(self, order_values):
        signatures = []
        for command in order_values:
            if len(command) < 3 or command[0] not in (0, 1):
                return None
            values = command[2]
            required = {"product_id", "qty", "price_unit", "tax_ids"}
            if not required.issubset(values):
                return None
            signatures.append(
                (
                    int(values["product_id"]),
                    self._timbro_decimal_signature(values["qty"]),
                    self._timbro_decimal_signature(values["price_unit"]),
                    self._timbro_decimal_signature(values.get("discount", 0)),
                    self._timbro_command_ids(values["tax_ids"]),
                    int(values.get("refunded_orderline_id") or 0),
                )
            )
        return tuple(sorted(signatures))

    @api.model
    def _timbro_pos_payment_input_signature(self, order_values):
        signatures = []
        for command in order_values:
            if len(command) < 3 or command[0] not in (0, 1):
                return None
            values = command[2]
            if "payment_method_id" not in values or "amount" not in values:
                return None
            signatures.append(
                (
                    int(values["payment_method_id"]),
                    self._timbro_decimal_signature(values["amount"]),
                )
            )
        return tuple(sorted(signatures))

    @api.model
    def _timbro_pos_replay_matches_source(self, values, existing_order):
        currency = existing_order.currency_id
        for key, current in (
            ("amount_total", existing_order.amount_total),
            ("amount_paid", existing_order.amount_paid),
            ("amount_return", existing_order.amount_return),
            ("amount_tax", existing_order.amount_tax),
        ):
            if key in values and currency.compare_amounts(values[key], current):
                return False
        if "to_invoice" in values and bool(values["to_invoice"]) != existing_order.to_invoice:
            return False
        if (
            values.get("l10n_do_document_code", existing_order.l10n_do_document_code)
            != existing_order.l10n_do_document_code
        ):
            return False
        if (
            values.get("fiscal_position_id")
            and int(values["fiscal_position_id"]) != existing_order.fiscal_position_id.id
        ):
            return False
        if values.get("partner_id") and int(values["partner_id"]) != existing_order.partner_id.id:
            return False

        if values.get("lines"):
            incoming = self._timbro_pos_line_input_signature(values["lines"])
            persisted = tuple(
                sorted(
                    (
                        line.product_id.id,
                        self._timbro_decimal_signature(line.qty),
                        self._timbro_decimal_signature(line.price_unit),
                        self._timbro_decimal_signature(line.discount or 0),
                        tuple(sorted(line.tax_ids.ids)),
                        line.refunded_orderline_id.id,
                    )
                    for line in existing_order.lines
                )
            )
            if incoming is None or incoming != persisted:
                return False
        if values.get("payment_ids"):
            incoming = self._timbro_pos_payment_input_signature(values["payment_ids"])
            persisted = tuple(
                sorted(
                    (
                        payment.payment_method_id.id,
                        self._timbro_decimal_signature(payment.amount),
                    )
                    for payment in existing_order.payment_ids
                )
            )
            if incoming is None or incoming != persisted:
                return False
        return True

    def process_saved_payments(self, order, existing_order):
        if existing_order.l10n_do_pos_fiscal_family == "e" and existing_order.is_singly_invoiced:
            currency = existing_order.currency_id
            if currency.compare_amounts(order.get("amount_total", 0.0), existing_order.amount_total) or (
                currency.compare_amounts(order.get("amount_paid", 0.0), existing_order.amount_paid)
            ):
                raise UserError(
                    self.env._("La factura de esta venta ya se emitió. Registra la propina en una venta nueva.")
                )
            return
        if existing_order.l10n_do_pos_fiscal_family == "e" and existing_order._timbro_pos_source_outbox():
            if not self._timbro_pos_replay_matches_source(order, existing_order):
                raise UserError(
                    self.env._(
                        "El comprobante fiscal de esta venta ya está retenido; registra el cambio en otra venta."
                    )
                )
            return
        super().process_saved_payments(order, existing_order)

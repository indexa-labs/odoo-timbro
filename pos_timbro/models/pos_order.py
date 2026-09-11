# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

from .pos_config import ORDINARY_DOCUMENT_CODES


class PosOrder(models.Model):
    _inherit = "pos.order"

    timbro_document_code = fields.Selection(
        selection=[
            ("31", "E31 · Crédito fiscal"),
            ("32", "E32 · Consumo"),
            ("45", "E45 · Gubernamental"),
        ],
        string="Tipo de comprobante Timbro",
        copy=False,
        readonly=True,
    )
    timbro_government_entity_kind = fields.Selection(
        selection=[
            ("central_government", "Gobierno central"),
            ("decentralized_or_autonomous", "Descentralizada o autónoma"),
            ("social_security", "Seguridad social"),
            ("other_noncommercial_government", "Otra entidad gubernamental no comercial"),
        ],
        string="Entidad gubernamental Timbro",
        copy=False,
        readonly=True,
    )
    timbro_government_authority_reference = fields.Char(
        string="Referencia de autoridad gubernamental Timbro",
        copy=False,
        readonly=True,
    )
    timbro_fiscal_state = fields.Selection(
        selection=[
            ("commercial_paid", "Pagado comercialmente"),
            ("fiscal_pending", "Fiscal pendiente"),
            ("fiscal_issued", "Fiscal emitido"),
            ("action_required", "Requiere acción fiscal"),
        ],
        string="Estado fiscal Timbro",
        compute="_compute_timbro_fiscal_state",
        store=True,
        readonly=True,
    )

    @api.depends(
        "state", "config_id.timbro_enabled", "account_move",
        "account_move.timbro_operation_status", "account_move.timbro_fiscal_number",
    )
    def _compute_timbro_fiscal_state(self):
        for order in self:
            if order.state not in ("paid", "done"):
                order.timbro_fiscal_state = False
            elif not order.config_id.timbro_enabled:
                order.timbro_fiscal_state = "commercial_paid"
            elif not order.account_move:
                order.timbro_fiscal_state = "fiscal_pending"
            elif order.account_move.timbro_fiscal_number or order.account_move.timbro_operation_status in {
                "accepted", "accepted_with_findings"
            }:
                order.timbro_fiscal_state = "fiscal_issued"
            elif order.account_move.timbro_operation_status in {
                "rejected", "authority_rejected", "intervention_required", "outcome_unknown", "blocked"
            }:
                order.timbro_fiscal_state = "action_required"
            else:
                order.timbro_fiscal_state = "fiscal_pending"

    @api.model
    def _timbro_payment_values(self, order):
        for command in order.get("payment_ids", []):
            if len(command) < 3 or command[0] not in (0, 1):
                continue
            payment_method_id = command[2].get("payment_method_id")
            payment_method = self.env["pos.payment.method"].browse(payment_method_id).exists()
            if not payment_method:
                raise ValidationError(_("El método de pago de la orden POS no existe."))
            if payment_method.type == "cash":
                continue
            if payment_method.type == "bank" and payment_method.payment_method_type == "terminal":
                continue
            raise UserError(_(
                "Timbro POS solo admite efectivo y terminales de pago. "
                "No se puede completar esta orden con %(method)s.",
                method=payment_method.display_name,
            ))

    @api.model
    def _timbro_prepare_order(self, order):
        config = self.env["pos.config"].browse(order.get("config_id") or 0)
        if not config.exists() and order.get("session_id"):
            config = self.env["pos.session"].browse(order["session_id"]).config_id
        if not config.timbro_enabled:
            return order
        if config.company_id != self.env.company and config.company_id not in self.env.companies:
            raise UserError(_("La configuración POS de Timbro pertenece a otra empresa."))
        self._timbro_payment_values(order)
        if not config.timbro_anonymous_partner_id:
            raise ValidationError(_("Configure el consumidor final anónimo antes de usar este POS."))
        partner_id = order.get("partner_id") or config.timbro_anonymous_partner_id.id
        partner = self.env["res.partner"].browse(partner_id).exists()
        if not partner or (partner.company_id and partner.company_id != config.company_id):
            raise ValidationError(_("El comprador de la orden POS no pertenece a la empresa del POS."))
        if not order.get("partner_id"):
            order["partner_id"] = config.timbro_anonymous_partner_id.id
        if config.timbro_anonymous_partner_id.vat:
            raise ValidationError(_("El consumidor final anónimo no puede tener identificador fiscal."))
        code = order.get("timbro_document_code") or config.timbro_default_document_code
        if code not in ORDINARY_DOCUMENT_CODES:
            raise ValidationError(_("El tipo de comprobante POS no está habilitado para este flujo."))
        if code in {"31", "45"} and not partner.vat:
            raise ValidationError(_("El tipo E%(code)s requiere seleccionar un cliente con RNC o cédula.", code=code))
        if code == "45" and not order.get("timbro_government_authority_reference"):
            raise ValidationError(_("El tipo E45 requiere la referencia de autoridad gubernamental antes de cobrar."))
        order["timbro_document_code"] = code
        order.setdefault("timbro_government_entity_kind", "central_government")
        order["to_invoice"] = True
        return order

    @api.model
    def _process_order(self, order, existing_order):
        order = self._timbro_prepare_order(order)
        return super()._process_order(order, existing_order)

    def _prepare_invoice_vals(self):
        vals = super()._prepare_invoice_vals()
        if len(self) == 1 and self.config_id.timbro_enabled:
            document_type = self.env["l10n_latam.document.type"].search([
                ("country_id.code", "=", "DO"),
                ("code", "=", self.timbro_document_code),
                ("internal_type", "=", "invoice"),
            ], limit=1)
            if not document_type:
                raise ValidationError(_(
                    "No existe el tipo de documento dominicano E%(code)s para esta empresa.",
                    code=self.timbro_document_code,
                ))
            vals["l10n_latam_document_type_id"] = document_type.id
            if self.timbro_document_code == "45":
                vals.update({
                    "timbro_government_entity_kind": self.timbro_government_entity_kind,
                    "timbro_government_authority_reference": self.timbro_government_authority_reference,
                })
        return vals

    def _get_invoice_post_context(self):
        context = super()._get_invoice_post_context()
        # Timbro owns the durable fiscal artifacts. POS must leave PDF delivery
        # to the connector/outbox and never download it from the payment callback.
        context["generate_pdf"] = False
        return context

    def _generate_pos_order_invoice(self):
        if self.account_move:
            return self.account_move
        return super()._generate_pos_order_invoice()

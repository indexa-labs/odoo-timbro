# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import os

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .checkout_client import TimbroPaymentsClient

ORDINARY_DOCUMENT_CODES = ("31", "32", "44", "45", "46")
CONSUMER_IDENTITY_THRESHOLD_DOP = 250000
REGISTER_DOCUMENT_NAMES = {
    "32": "Facturas de Consumo (E32)",
    "31": "Facturas de Crédito Fiscal (E31)",
    "45": "Facturas Gubernamentales (E45)",
    "34": "Notas de Crédito (E34)",
}
READY_SALE_PHRASES = {
    "32": "a Consumidor final",
    "31": "con Crédito fiscal",
    "45": "a entidades gubernamentales",
}
BROWSER_CONFIG_FIELDS = frozenset(
    {
        "timbro_enabled",
        "timbro_anonymous_partner_id",
        "checkout_enabled",
        "checkout_payment_method_id",
    }
)


def _spanish_list(items, conjunction):
    if len(items) < 2:
        return "".join(items)
    return f"{', '.join(items[:-1])} {conjunction} {items[-1]}"


class PosConfig(models.Model):
    _inherit = "pos.config"

    timbro_enabled = fields.Boolean(
        string="Use Timbro invoicing",
    )
    timbro_anonymous_partner_id = fields.Many2one(
        "res.partner",
        string="Consumidor final anónimo",
        domain="['|', ('company_id', '=', False), ('company_id', '=', company_id)]",
        help="Cliente anónimo de esta empresa. Debe quedar sin RNC ni otro identificador fiscal.",
    )
    checkout_enabled = fields.Boolean(
        string="Usar Checkout Timbro",
        help="Reserva y reconcilia el cobro de esta orden POS en el Checkout de Timbro.",
        copy=False,
    )
    checkout_api_origin = fields.Char(
        string="Origen de la API de pagos",
        help="Origen HTTPS de la API de Timbro, por ejemplo https://api.timbro.do. No incluya rutas ni credenciales.",
        copy=False,
    )
    checkout_merchant_account_id = fields.Char(
        string="Cuenta mercantil Checkout",
        help="Identificador público de la cuenta mercantil en Checkout.",
        copy=False,
    )
    checkout_api_credential_env = fields.Char(
        string="Variable de credencial de pagos",
        help="Nombre de la variable de entorno del servidor que contiene la credencial mercantil.",
        copy=False,
    )
    checkout_environment = fields.Selection(
        [("test", "Pruebas"), ("live", "Producción")],
        string="Entorno Checkout",
        default="test",
        required=True,
        copy=False,
    )
    checkout_payment_method_id = fields.Many2one(
        "pos.payment.method",
        string="Método de pago Checkout",
        domain="[('company_id', '=', company_id)]",
        help="Método bancario único usado para las asignaciones capturadas por Checkout.",
        copy=False,
    )
    checkout_allow_splits = fields.Boolean(string="Permitir pagos divididos", default=True, copy=False)
    checkout_allow_tips = fields.Boolean(string="Permitir propina voluntaria", default=False, copy=False)
    checkout_readiness = fields.Selection(
        [("not_configured", "No configurado"), ("ready", "Listo"), ("blocked", "Requiere acción")],
        compute="_compute_checkout_readiness",
        string="Preparación Checkout",
    )

    def _checkout_tip_product(self):
        """Read the native POS tip product independently of the caller's product rules."""
        self.ensure_one()
        return self.sudo().with_context(active_test=False).tip_product_id

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if "timbro_anonymous_partner_id" not in vals:
                company = self.env["res.company"].browse(vals.get("company_id")) or self.env.company
                vals["timbro_anonymous_partner_id"] = company.timbro_final_consumer_partner_id.id
        return super().create(vals_list)

    @api.constrains("timbro_enabled", "timbro_anonymous_partner_id", "company_id")
    def _check_timbro_anonymous_partner(self):
        for config in self.filtered("timbro_enabled"):
            if config.company_id.country_id.code != "DO":
                raise ValidationError(_("Timbro POS solo puede activarse para una empresa de República Dominicana."))
            partner = config.timbro_anonymous_partner_id
            if not partner:
                raise ValidationError(_("Configure el consumidor final anónimo antes de activar Timbro."))
            if partner.company_id and partner.company_id != config.company_id:
                raise ValidationError(_("El consumidor final debe pertenecer a la misma empresa del POS."))
            if partner.vat:
                raise ValidationError(_("El consumidor final anónimo no puede tener RNC ni otro identificador fiscal."))

    @api.constrains("timbro_enabled", "set_tip_after_payment")
    def _check_timbro_tip_timing(self):
        if self.filtered(lambda config: config.timbro_enabled and config.set_tip_after_payment):
            raise ValidationError(_("Con Timbro activo, la propina se registra antes del pago."))

    @api.depends(
        "checkout_enabled",
        "checkout_api_origin",
        "checkout_merchant_account_id",
        "checkout_api_credential_env",
        "checkout_payment_method_id",
        "checkout_payment_method_id.type",
        "checkout_payment_method_id.timbro_checkout_dedicated",
        "payment_method_ids",
        "checkout_allow_tips",
        "tip_product_id",
    )
    def _compute_checkout_readiness(self):
        for config in self:
            tip_product = config._checkout_tip_product()
            configured = all(
                (
                    config.checkout_api_origin,
                    config.checkout_merchant_account_id,
                    config.checkout_api_credential_env,
                    config.checkout_payment_method_id,
                    config.checkout_payment_method_id in config.payment_method_ids,
                    config.checkout_payment_method_id.type == "bank",
                    config.checkout_payment_method_id.timbro_checkout_dedicated,
                    not config.checkout_allow_tips or (tip_product and tip_product.active),
                )
            )
            config.checkout_readiness = (
                "ready"
                if config.checkout_enabled and configured
                else ("blocked" if config.checkout_enabled else "not_configured")
            )

    @api.constrains(
        "checkout_enabled",
        "checkout_api_origin",
        "checkout_merchant_account_id",
        "checkout_api_credential_env",
        "checkout_payment_method_id",
        "payment_method_ids",
        "checkout_allow_tips",
        "tip_product_id",
        "company_id",
    )
    def _check_checkout_configuration(self):
        for config in self.filtered("checkout_enabled"):
            if config.company_id.country_id.code != "DO":
                raise ValidationError(
                    _("Checkout Timbro solo puede activarse para una empresa de República Dominicana.")
                )
            if not config.checkout_api_origin or not config.checkout_api_origin.startswith("https://"):
                raise ValidationError(_("Configure el origen HTTPS de la API de pagos antes de activar Checkout."))
            if not config.checkout_merchant_account_id or not config.checkout_api_credential_env:
                raise ValidationError(_("Configure la cuenta mercantil y la variable de credencial de Checkout."))
            if not config.checkout_payment_method_id:
                raise ValidationError(_("Configure un método bancario dedicado para Checkout."))
            method = config.checkout_payment_method_id
            if method not in config.payment_method_ids:
                raise ValidationError(_("El método Checkout debe estar habilitado en esta configuración POS."))
            if method.company_id != config.company_id or method.type != "bank":
                raise ValidationError(_("El método Checkout debe ser bancario y pertenecer a la empresa del POS."))
            if not method.timbro_checkout_dedicated:
                raise ValidationError(_("Marque el método bancario como dedicado a Checkout antes de activarlo."))
            if config.checkout_allow_tips:
                tip_product = config._checkout_tip_product()
                if not tip_product or not tip_product.active:
                    raise ValidationError(
                        _("Configure el producto contable de propina antes de permitir propina voluntaria.")
                    )
                if tip_product.company_id not in (False, config.company_id):
                    raise ValidationError(_("El producto de propina debe pertenecer a la empresa del POS."))

    def _checkout_client(self):
        self.ensure_one()
        if not self.checkout_enabled:
            raise ValidationError(_("Checkout Timbro no está activado para este POS."))
        credential = os.environ.get(self.checkout_api_credential_env or "")
        return TimbroPaymentsClient(self.checkout_api_origin, credential)

    def get_limited_partners_loading(self, offset=0):
        partner_ids = super().get_limited_partners_loading(offset)
        for config in self.filtered("timbro_enabled"):
            partner = config.timbro_anonymous_partner_id
            if partner and (partner.id,) not in partner_ids:
                partner_ids.append((partner.id,))
        return partner_ids

    def _timbro_consumer_identity_threshold(self):
        self.ensure_one()
        dop = self.env.ref("base.DOP")
        return dop._convert(
            CONSUMER_IDENTITY_THRESHOLD_DOP,
            self.currency_id,
            self.company_id,
            fields.Date.context_today(self),
        )

    @api.constrains("timbro_enabled", "journal_id", "closing_journal_id", "company_id")
    def _check_timbro_sale_journals(self):
        configs = self.filtered("timbro_enabled")
        configs._check_company(["journal_id", "closing_journal_id"])
        for config in configs:
            if not config.journal_id or config.journal_id.type != "sale":
                raise ValidationError(self.env._("Select a sales journal for invoices in the POS settings"))
            if not config.closing_journal_id or config.closing_journal_id.type != "sale":
                raise ValidationError(self.env._("Select a sales journal for session closing in the POS settings"))

    def check_timbro_sale_readiness(self, document_code):
        """Check a new collection; never call this to reconcile an existing payment."""
        self.ensure_one()
        self.check_access("read")
        if not self.timbro_enabled:
            return True
        if document_code not in ORDINARY_DOCUMENT_CODES:
            raise UserError(self.env._("This invoice type is unavailable at this register"))
        self._check_timbro_sale_journals()
        # The caller's config access scopes this read to its company. No secrets are returned.
        company = self.company_id.sudo()
        blocker = company._timbro_sending_blocker()
        if blocker:
            raise UserError(blocker)
        if not company._timbro_can_issue(document_code):
            raise UserError(
                self.env._(
                    "E%(code)s invoicing is unavailable. Ask an accounting manager to review Timbro setup",
                    code=document_code,
                )
            )
        return True

    def _timbro_readiness_warning(self):
        self.ensure_one()
        company = self.company_id.sudo()
        if not self.timbro_enabled or company.timbro_numbering_mode == "external":
            return False
        ready = set(
            company.timbro_numbering_readiness_ids.filtered(lambda row: row.status == "ready").mapped("document_type")
        )
        if company.timbro_connection_state != "connected" or company._timbro_issuer_mismatch():
            ready = set()
        missing = [name for code, name in REGISTER_DOCUMENT_NAMES.items() if code not in ready]
        if not missing:
            return False
        ready_sales = [phrase for code, phrase in READY_SALE_PHRASES.items() if code in ready]
        if not ready_sales:
            return _("Todavía no puedes emitir facturas. Las ventas se registran y sus facturas quedan pendientes.")
        blocked = _("Todavía no puedes emitir %(types)s.", types=_spanish_list(missing, "ni"))
        still_working = _("Las ventas %(sales)s sí funcionan.", sales=_spanish_list(ready_sales, "y"))
        return f"{blocked} {still_working}"

    @api.model
    def _load_pos_data_read(self, records, config):
        result = super()._load_pos_data_read(records, config)
        if result:
            values = result[0]
            for name in [
                name
                for name in values
                if name.startswith(("timbro_", "checkout_")) and name not in BROWSER_CONFIG_FIELDS
            ]:
                del values[name]
            if config.timbro_enabled:
                values["_timbro_consumer_identity_threshold"] = config._timbro_consumer_identity_threshold()
                values["_timbro_readiness_warning"] = config._timbro_readiness_warning()
        return result

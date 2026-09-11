# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import os

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

from .checkout_client import TimbroPaymentsClient


ORDINARY_DOCUMENT_CODES = ("31", "32", "45")


class PosConfig(models.Model):
    _inherit = "pos.config"

    timbro_enabled = fields.Boolean(
        string="Usar facturación fiscal Timbro",
        help="Crea una factura de Odoo por cada venta POS pagada y la envía al flujo fiscal del conector.",
    )
    timbro_anonymous_partner_id = fields.Many2one(
        "res.partner",
        string="Consumidor final anónimo",
        domain="['|', ('company_id', '=', False), ('company_id', '=', company_id)]",
        help="Cliente anónimo de esta empresa. Debe quedar sin RNC ni otro identificador fiscal.",
    )
    timbro_default_document_code = fields.Selection(
        selection=[
            ("31", "E31 · Crédito fiscal"),
            ("32", "E32 · Consumo"),
            ("45", "E45 · Gubernamental"),
        ],
        string="Tipo fiscal inicial",
        default="32",
        required=True,
        help="El cajero puede cambiar este tipo en cada orden antes de cobrar.",
    )
    checkout_enabled = fields.Boolean(
        string="Usar Checkout Timbro",
        help="Reserva y reconcilia el cobro de esta orden POS en el Checkout de Timbro.",
        copy=False,
    )
    checkout_api_origin = fields.Char(
        string="Origen de la API de pagos",
        help="Origen HTTPS de la API de Timbro, por ejemplo https://api.timbro.dev. No incluya rutas ni credenciales.",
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
    checkout_tip_product_id = fields.Many2one(
        "product.product",
        string="Producto de propina voluntaria",
        domain="[('sale_ok', '=', True), ('company_id', 'in', [False, company_id])]",
        help="Producto contable para la propina voluntaria; queda fuera del contenido fiscal declarado.",
        copy=False,
    )
    checkout_readiness = fields.Selection(
        [("not_configured", "No configurado"), ("ready", "Listo"), ("blocked", "Requiere acción")],
        compute="_compute_checkout_readiness",
        string="Preparación Checkout",
    )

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

    @api.depends(
        "checkout_enabled", "checkout_api_origin", "checkout_merchant_account_id",
        "checkout_api_credential_env", "checkout_payment_method_id",
        "checkout_payment_method_id.type", "checkout_payment_method_id.timbro_checkout_dedicated",
        "payment_method_ids", "checkout_allow_tips", "checkout_tip_product_id",
    )
    def _compute_checkout_readiness(self):
        for config in self:
            configured = all((
                config.checkout_api_origin,
                config.checkout_merchant_account_id,
                config.checkout_api_credential_env,
                config.checkout_payment_method_id,
                config.checkout_payment_method_id in config.payment_method_ids,
                config.checkout_payment_method_id.type == "bank",
                config.checkout_payment_method_id.timbro_checkout_dedicated,
                not config.checkout_allow_tips or config.checkout_tip_product_id,
            ))
            config.checkout_readiness = "ready" if config.checkout_enabled and configured else (
                "blocked" if config.checkout_enabled else "not_configured"
            )

    @api.constrains(
        "checkout_enabled", "checkout_api_origin", "checkout_merchant_account_id",
        "checkout_api_credential_env", "checkout_payment_method_id", "payment_method_ids",
        "checkout_allow_tips", "checkout_tip_product_id", "company_id",
    )
    def _check_checkout_configuration(self):
        for config in self.filtered("checkout_enabled"):
            if config.company_id.country_id.code != "DO":
                raise ValidationError(_("Checkout Timbro solo puede activarse para una empresa de República Dominicana."))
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
            if config.checkout_allow_tips and not config.checkout_tip_product_id:
                raise ValidationError(_("Configure el producto contable de propina antes de permitir propina voluntaria."))
            if config.checkout_tip_product_id and config.checkout_tip_product_id.company_id not in (False, config.company_id):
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

    @api.model
    def _load_pos_data_read(self, records, config):
        result = super()._load_pos_data_read(records, config)
        if result:
            # Keep the browser contract explicit. The related partner is loaded
            # through get_limited_partners_loading and remains company scoped.
            result[0].update({
                "timbro_enabled": config.timbro_enabled,
                "timbro_anonymous_partner_id": config.timbro_anonymous_partner_id.id or False,
                "timbro_default_document_code": config.timbro_default_document_code,
                # No API origin, account, or credential fields are loaded into the browser.
                "checkout_enabled": config.checkout_enabled,
                "checkout_allow_splits": config.checkout_allow_splits,
                "checkout_allow_tips": config.checkout_allow_tips,
            })
        return result


class PosPaymentMethod(models.Model):
    _inherit = "pos.payment.method"

    timbro_checkout_dedicated = fields.Boolean(
        string="Método Checkout dedicado",
        help="Este método bancario solo recibe asignaciones capturadas por Checkout Timbro.",
    )

    def _timbro_dgii_payment_method(self):
        self.ensure_one()
        if self.type == "cash":
            return "1"
        if self.type == "bank" and self.payment_method_type == "terminal":
            return "3"
        raise UserError(_(
            "El método de pago %(method)s no tiene una forma de pago DGII admitida por Timbro POS.",
            method=self.display_name,
        ))

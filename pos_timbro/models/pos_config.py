# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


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

    @api.constrains("timbro_enabled", "timbro_anonymous_partner_id", "company_id")
    def _check_timbro_anonymous_partner(self):
        for config in self.filtered("timbro_enabled"):
            if config.company_id.country_id.code != "DO":
                raise ValidationError(_("Timbro POS solo puede activarse para una empresa de República Dominicana."))
            if config.module_pos_restaurant:
                raise ValidationError(_("Timbro POS no está disponible para configuraciones de restaurante en este alcance."))
            partner = config.timbro_anonymous_partner_id
            if not partner:
                raise ValidationError(_("Configure el consumidor final anónimo antes de activar Timbro."))
            if partner.company_id and partner.company_id != config.company_id:
                raise ValidationError(_("El consumidor final debe pertenecer a la misma empresa del POS."))
            if partner.vat:
                raise ValidationError(_("El consumidor final anónimo no puede tener RNC ni otro identificador fiscal."))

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
            })
        return result

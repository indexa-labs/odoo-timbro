# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import config as server_config

from .checkout_client import key_mode, payments_client

PAYMENTS_ORIGIN = "https://api.timbro.do"


class ResCompany(models.Model):
    _inherit = "res.company"

    @api.constrains("timbro_final_consumer_partner_id")
    def _check_timbro_final_consumer_partner(self):
        for company in self:
            partner = company.timbro_final_consumer_partner_id
            if not partner and self.env["pos.config"].search_count(
                [("company_id", "=", company.id), ("l10n_do_pos_fiscal_family", "=", "e")]
            ):
                raise ValidationError(self.env._("La empresa necesita un consumidor final mientras use POS Timbro."))
            if partner and (partner.vat or (partner.company_id and partner.company_id != company)):
                raise ValidationError(
                    self.env._(
                        "El consumidor final debe pertenecer a la empresa y permanecer sin identificador fiscal."
                    )
                )

    @api.model
    def _load_pos_data_fields(self, config):
        return [*super()._load_pos_data_fields(config), "timbro_final_consumer_partner_id"]

    def _timbro_payments_key(self):
        self.ensure_one()
        return self.env["pos_timbro.payments_key"].sudo().search([("company_id", "=", self.id)], limit=1).secret

    def _timbro_payments_environment(self):
        return key_mode(self._timbro_payments_key() or "")

    def _timbro_payments_client(self):
        key = self._timbro_payments_key()
        if not key:
            raise UserError(self.env._("Un administrador debe pegar la clave de pagos de Timbro en Ajustes."))
        return payments_client(key, server_config.get("pos_timbro_origin") or PAYMENTS_ORIGIN)

    def _timbro_set_payments_key(self, key):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(self.env._("Solo un administrador de Odoo puede cambiar la clave de pagos de Timbro."))
        key = (key or "").strip()
        if not key_mode(key):
            raise UserError(
                self.env._("Esa no es una clave secreta de pagos. Cópiala completa desde Timbro; empieza con sk_.")
            )
        Key = self.env["pos_timbro.payments_key"].sudo()
        Key.search([("company_id", "=", self.id)]).unlink()
        Key.create({"company_id": self.id, "secret": key})

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class ResPartner(models.Model):
    _inherit = "res.partner"

    timbro_commercial_e44_buyer_kind = fields.Selection(related="commercial_partner_id.timbro_e44_buyer_kind")
    timbro_foreign_buyer = fields.Boolean(compute="_compute_timbro_foreign_buyer")

    @api.depends(
        "commercial_partner_id.timbro_fiscal_identity_kind",
        "commercial_partner_id.country_id",
    )
    def _compute_timbro_foreign_buyer(self):
        for partner in self:
            partner.timbro_foreign_buyer = partner._timbro_is_foreign_buyer()

    def write(self, vals):
        if vals.get("vat"):
            configs = self.env["pos.config"].search(
                [
                    ("l10n_do_pos_fiscal_family", "=", "e"),
                    ("timbro_anonymous_partner_id", "in", self.ids),
                ]
            )
            if configs:
                raise ValidationError(
                    self.env._("El consumidor final anónimo de Timbro debe permanecer sin RNC ni identificador fiscal.")
                )
        return super().write(vals)

    @api.model
    def _load_pos_data_fields(self, config):
        return [
            *super()._load_pos_data_fields(config),
            "timbro_fiscal_identity_kind",
            "timbro_commercial_e44_buyer_kind",
            "timbro_foreign_buyer",
        ]

    def _timbro_has_domestic_tax_id(self):
        self.ensure_one()
        return bool(self.vat) and not self._timbro_is_foreign_buyer()

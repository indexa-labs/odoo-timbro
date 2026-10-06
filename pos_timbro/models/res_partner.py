# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class ResPartner(models.Model):
    _inherit = "res.partner"

    l10n_do_commercial_e44_buyer_kind = fields.Selection(
        related="commercial_partner_id.l10n_do_e44_buyer_kind", string="Company E44 identity"
    )
    l10n_do_foreign_buyer = fields.Boolean(string="Foreign buyer", compute="_compute_l10n_do_foreign_buyer")

    @api.depends(
        "commercial_partner_id.l10n_do_fiscal_identity_kind",
        "commercial_partner_id.country_id",
    )
    def _compute_l10n_do_foreign_buyer(self):
        for partner in self:
            partner.l10n_do_foreign_buyer = partner._timbro_is_foreign_buyer()

    def write(self, vals):
        if vals.get("vat"):
            companies = self.env["res.company"].search([("l10n_do_final_consumer_partner_id", "in", self.ids)])
            if companies:
                raise ValidationError(
                    self.env._("The anonymous Timbro final consumer must have no RNC or other tax ID.")
                )
        return super().write(vals)

    @api.model
    def _load_pos_data_fields(self, config):
        return [
            *super()._load_pos_data_fields(config),
            "l10n_do_fiscal_identity_kind",
            "l10n_do_commercial_e44_buyer_kind",
            "l10n_do_foreign_buyer",
        ]

    def _timbro_has_domestic_tax_id(self):
        self.ensure_one()
        return bool(self.vat) and not self._timbro_is_foreign_buyer()

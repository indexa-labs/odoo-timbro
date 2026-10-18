# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    l10n_do_commercial_buyer_identity = fields.Selection(
        related="commercial_partner_id.l10n_do_buyer_identity", string="Company Buyer Identity"
    )
    l10n_do_foreign_buyer = fields.Boolean(string="Foreign Buyer", compute="_compute_l10n_do_foreign_buyer")

    @api.depends(
        "commercial_partner_id.l10n_do_buyer_identity",
        "commercial_partner_id.country_id",
    )
    def _compute_l10n_do_foreign_buyer(self):
        for partner in self:
            partner.l10n_do_foreign_buyer = partner._l10n_do_is_foreign_buyer()

    @api.model
    def _load_pos_data_fields(self, config):
        return [
            *super()._load_pos_data_fields(config),
            "l10n_do_buyer_identity",
            "l10n_do_commercial_buyer_identity",
            "l10n_do_foreign_buyer",
            "l10n_do_government_entity_kind",
        ]

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.exceptions import ValidationError


class ResCompany(models.Model):
    _inherit = "res.company"

    @api.constrains("l10n_do_final_consumer_partner_id")
    def _check_timbro_final_consumer_partner(self):
        for company in self:
            partner = company.l10n_do_final_consumer_partner_id
            if not partner and self.env["pos.config"].search_count(
                [("company_id", "=", company.id), ("l10n_do_pos_fiscal_family", "=", "e")]
            ):
                raise ValidationError(
                    self.env._("The company needs a final consumer while it uses Timbro at the point of sale.")
                )

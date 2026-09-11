# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models, _
from odoo.exceptions import ValidationError


class ResPartner(models.Model):
    _inherit = "res.partner"

    def write(self, vals):
        if vals.get("vat"):
            configs = self.env["pos.config"].search([
                ("timbro_enabled", "=", True),
                ("timbro_anonymous_partner_id", "in", self.ids),
            ])
            if configs:
                raise ValidationError(_(
                    "El consumidor final anónimo de Timbro debe permanecer sin RNC ni identificador fiscal."
                ))
        return super().write(vals)

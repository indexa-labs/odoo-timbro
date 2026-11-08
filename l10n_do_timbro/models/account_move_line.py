# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    l10n_do_timbro_item_kind = fields.Selection(
        [("good", "Good"), ("service", "Service")],
        string="Good or service",
        help="What the e-CF declares for this line. When empty, the product's type decides.",
    )

    def _l10n_do_timbro_item_kind(self):
        """The e-CF item kind: the line's own, or its product's type; a line without either is a good."""
        self.ensure_one()
        return self.l10n_do_timbro_item_kind or ("service" if self.product_id.type == "service" else "good")

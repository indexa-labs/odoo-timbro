# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _l10n_do_timbro_item_kind(self):
        """Return the e-CF item kind ('good' or 'service') from l10n_do_fiscal's l10n_do_item_kind."""
        self.ensure_one()
        kind = self.l10n_do_item_kind or (
            "goods" if self.product_id and self.product_id.type != "service" else "service"
        )
        return "good" if kind == "goods" else "service"

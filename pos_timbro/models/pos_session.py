# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class PosSession(models.Model):
    _inherit = "pos.session"

    l10n_do_pos_fiscal_family = fields.Selection(
        selection_add=[("e", "E-series (e-CF)")],
        ondelete={"e": "set null"},
    )

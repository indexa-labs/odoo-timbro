# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    timbro_checkout_tip = fields.Boolean(
        string="Propina voluntaria Checkout",
        readonly=True,
        copy=False,
        help="Línea contable de propina Checkout excluida del contenido fiscal declarado.",
    )

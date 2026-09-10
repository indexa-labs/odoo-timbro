# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class AccountTax(models.Model):
    _inherit = "account.tax"

    timbro_tax_treatment = fields.Selection(
        [
            ("itbis_18", "ITBIS 18%"),
            ("itbis_16", "ITBIS 16%"),
            ("zero_rated", "Zero rated"),
            ("exempt", "Exempt"),
            ("non_billable", "Non-billable"),
        ],
        string="Timbro tax treatment",
        help="Explicit source mapping only; this connector does not calculate Dominican tax rules.",
    )

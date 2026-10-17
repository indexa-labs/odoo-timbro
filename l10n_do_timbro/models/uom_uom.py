# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models

from ..mapping.values import DGII_UNITS


class UomUom(models.Model):
    _inherit = "uom.uom"

    l10n_do_unit_code = fields.Selection(
        [(code, f"{label} ({code})") for code, _name, label in DGII_UNITS],
        string="DGII Unit",
        copy=False,
        index=True,
        help="DGII unit code for this unit of measure. e-CF lines in a unit without a code are reported as Unit (43).",
    )
    _l10n_do_unit_code_unique = models.Constraint(
        "unique(l10n_do_unit_code)",
        "That DGII unit code is already on another unit of measure.",
    )

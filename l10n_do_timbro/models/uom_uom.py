# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class UomUom(models.Model):
    _inherit = "uom.uom"

    # The DGII units that Timbro issues; keep in step with the mapping's UNITS table.
    l10n_do_unit_code = fields.Selection(
        [
            ("43", "Unit (43)"),
            ("21", "Kilogram (21)"),
            ("24", "Litre (24)"),
            ("26", "Metre (26)"),
            ("34", "Piece (34)"),
        ],
        string="DGII Unit",
        copy=False,
        index=True,
        help="DGII UnidadMedida of this unit. e-CF lines in a unit without one are reported as units (43).",
    )
    _l10n_do_unit_code_unique = models.Constraint(
        "unique(l10n_do_unit_code)",
        "That DGII unit code is already on another unit of measure.",
    )

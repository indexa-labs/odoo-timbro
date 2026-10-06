# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class UomUom(models.Model):
    _inherit = "uom.uom"

    l10n_do_unit_code = fields.Char(
        string="DGII unit code",
        size=2,
        copy=False,
        index=True,
        help="DGII UnidadMedida code for this unit",
    )

    _l10n_do_unit_code_format = models.Constraint(
        "CHECK(l10n_do_unit_code IS NULL OR l10n_do_unit_code ~ '^[0-9]{2}$')",
        "The DGII unit code has two digits.",
    )
    _l10n_do_unit_code_unique = models.Constraint(
        "unique(l10n_do_unit_code)",
        "That DGII unit code is already on another unit of measure.",
    )

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class UomUom(models.Model):
    _inherit = "uom.uom"

    timbro_dgii_unit_code = fields.Char(
        string="Código de unidad DGII",
        size=2,
        copy=False,
        index=True,
        help="Código de UnidadMedida usado para emitir y contabilizar e-CF con Timbro",
    )

    _timbro_dgii_unit_code_format = models.Constraint(
        "CHECK(timbro_dgii_unit_code IS NULL OR timbro_dgii_unit_code ~ '^[0-9]{2}$')",
        "The DGII unit code must contain exactly two digits.",
    )
    _timbro_dgii_unit_code_unique = models.Constraint(
        "unique(timbro_dgii_unit_code)",
        "A DGII unit code can belong to only one Odoo unit of measure.",
    )

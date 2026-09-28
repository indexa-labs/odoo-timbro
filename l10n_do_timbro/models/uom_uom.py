# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class UomUom(models.Model):
    _inherit = "uom.uom"

    timbro_dgii_unit_code = fields.Char(
        string="Código de unidad para la DGII",
        size=2,
        copy=False,
        index=True,
        help="Código de UnidadMedida de la DGII para esta unidad",
    )

    _timbro_dgii_unit_code_format = models.Constraint(
        "CHECK(timbro_dgii_unit_code IS NULL OR timbro_dgii_unit_code ~ '^[0-9]{2}$')",
        "El código de unidad de la DGII tiene dos dígitos.",
    )
    _timbro_dgii_unit_code_unique = models.Constraint(
        "unique(timbro_dgii_unit_code)",
        "Ese código de unidad de la DGII ya está en otra unidad de medida.",
    )

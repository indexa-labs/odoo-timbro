# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later


from odoo import fields, models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    l10n_do_measurement_unit = fields.Char(
        string="DGII Unit of Measure",
        default="43",
        copy=False,
        help="DGII unit code for the Comprobante para Regímenes Especiales (E44) and the Factura de Exportación (E46).",
    )

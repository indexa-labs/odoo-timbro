# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later


from odoo import fields, models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    l10n_do_measurement_unit = fields.Char(
        string="Unidad de medida para la DGII",
        default="43",
        copy=False,
        help="Código de unidad de la DGII para el Comprobante para Regímenes Especiales (E44) "
        "y la Factura de Exportación (E46).",
    )

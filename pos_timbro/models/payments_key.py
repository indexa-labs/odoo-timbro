# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class TimbroPaymentsKey(models.Model):
    """The company's Timbro Payments secret key; no access rows, read only through sudo()."""

    _name = "pos_timbro.payments_key"
    _description = "Clave de pagos de Timbro"

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="cascade")
    secret = fields.Char(required=True)

    _company_unique = models.Constraint(
        "unique(company_id)",
        "Cada negocio tiene una sola clave de pagos.",
    )

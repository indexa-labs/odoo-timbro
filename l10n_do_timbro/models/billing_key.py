# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class TimbroBillingKey(models.Model):
    """The company's Clave de facturación; no access rows, read only through sudo()."""

    _name = "l10n_do_timbro.billing_key"
    _description = "Clave de facturación de Timbro"

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="cascade")
    secret = fields.Char(required=True)

    _company_unique = models.Constraint(
        "unique(company_id)",
        "Cada negocio tiene una sola clave de facturación.",
    )

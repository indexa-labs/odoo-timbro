# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from ..mapping import ADDITIONAL_TAX_CODES


class AccountTax(models.Model):
    _inherit = "account.tax"

    l10n_do_tax_classification = fields.Selection(
        selection_add=[("special_regime_additional", "Additional Tax (Comprobante para Regímenes Especiales, E44)")],
        ondelete={"special_regime_additional": "set null"},
    )
    l10n_do_special_regime_additional_code = fields.Selection(
        [(code, code) for code in sorted(ADDITIONAL_TAX_CODES)],
        string="Additional Tax Code (Comprobante para Regímenes Especiales, E44)",
        compute="_compute_l10n_do_special_regime_additional_code",
        store=True,
        readonly=False,
        help="DGII code of another additional tax of the Comprobante para Regímenes Especiales (E44).",
    )

    @api.depends("l10n_do_tax_classification")
    def _compute_l10n_do_special_regime_additional_code(self):
        for tax in self:
            if tax.l10n_do_tax_classification != "special_regime_additional":
                tax.l10n_do_special_regime_additional_code = False

    @api.constrains("l10n_do_tax_classification", "l10n_do_special_regime_additional_code")
    def _check_timbro_special_regime_additional_code(self):
        if any(
            (tax.l10n_do_tax_classification == "special_regime_additional")
            != bool(tax.l10n_do_special_regime_additional_code)
            for tax in self
        ):
            raise ValidationError(
                self.env._(
                    "An additional tax of the Comprobante para Regímenes Especiales (E44) needs its DGII code, "
                    "and only that classification has one."
                )
            )

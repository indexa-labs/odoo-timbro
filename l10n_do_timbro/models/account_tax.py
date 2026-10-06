# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class AccountTax(models.Model):
    _inherit = "account.tax"

    l10n_do_special_regime_additional_code = fields.Selection(
        [(code, code) for code in ("001", "002", "003", "004", "005")],
        string="E44 additional tax code",
        help="DGII code of another additional tax of the Comprobante para Regímenes Especiales (E44).",
    )

    l10n_do_withholding = fields.Selection(
        [("itbis", "Withheld ITBIS"), ("income_tax", "Withheld ISR")],
        string="DGII withholding",
        help="Marks a negative purchase tax as the ITBIS or ISR withholding that the document reports.",
    )

    def _l10n_do_fiscal_is_unclassified(self):
        self.ensure_one()
        return (
            super()._l10n_do_fiscal_is_unclassified()
            and not self.l10n_do_special_regime_additional_code
            and not self.l10n_do_withholding
        )

    @api.constrains(
        "l10n_do_fiscal_tax_treatment",
        "l10n_do_fiscal_additional_tax",
        "l10n_do_special_regime_additional_code",
        "l10n_do_withholding",
    )
    def _check_timbro_tax_classification(self):
        if any(
            tax.l10n_do_withholding
            and (
                tax.l10n_do_fiscal_tax_treatment
                or tax.l10n_do_fiscal_additional_tax != "none"
                or tax.l10n_do_special_regime_additional_code
            )
            for tax in self
        ):
            raise ValidationError(self.env._("A withholding cannot also be a base tax or an additional tax."))
        if any(tax.l10n_do_special_regime_additional_code and tax.l10n_do_fiscal_tax_treatment for tax in self):
            raise ValidationError(
                self.env._(
                    "An additional tax of the Comprobante para Regímenes Especiales (E44) cannot also have a "
                    "base tax treatment."
                )
            )

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class AccountTax(models.Model):
    _inherit = "account.tax"

    l10n_do_special_regime_additional_code = fields.Selection(
        [(code, code) for code in ("001", "002", "003", "004", "005")],
        string="Código de impuesto adicional E44",
        help="Código de la DGII de otro impuesto adicional del Comprobante para Regímenes Especiales (E44).",
    )

    l10n_do_withholding = fields.Selection(
        [("itbis", "ITBIS retenido"), ("income_tax", "ISR retenido")],
        string="Retención para la DGII",
        help="Marca un impuesto negativo de compras como la retención de ITBIS o de ISR que reporta el comprobante.",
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
            raise ValidationError(self.env._("Una retención no puede ser también impuesto base ni impuesto adicional."))
        if any(tax.l10n_do_special_regime_additional_code and tax.l10n_do_fiscal_tax_treatment for tax in self):
            raise ValidationError(
                self.env._(
                    "Un impuesto adicional del Comprobante para Regímenes Especiales (E44) no puede tener también "
                    "tratamiento de impuesto base."
                )
            )

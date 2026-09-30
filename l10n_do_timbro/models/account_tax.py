# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class AccountTax(models.Model):
    _inherit = "account.tax"

    timbro_tax_treatment = fields.Selection(
        [
            ("itbis_18", "ITBIS 18%"),
            ("itbis_16", "ITBIS 16%"),
            ("zero_rated", "Tasa cero"),
            ("exempt", "Exento"),
            ("non_billable", "No facturable"),
        ],
        string="Tratamiento para la DGII",
        help="Cómo declara la DGII este impuesto. Odoo no lo deduce del nombre del impuesto.",
    )
    timbro_additional_tax = fields.Selection(
        [("none", "Impuesto fiscal base"), ("legal_tip", "Propina legal")],
        string="Impuesto adicional",
        default="none",
        help="Clasifica una propina legal por separado del tratamiento ITBIS base de la línea.",
    )
    timbro_special_regime_additional_code = fields.Selection(
        [(code, code) for code in ("001", "002", "003", "004", "005")],
        string="Código de impuesto adicional E44",
        help="Código de la DGII de otro impuesto adicional del Comprobante para Regímenes Especiales (E44).",
    )

    timbro_withholding = fields.Selection(
        [("itbis", "ITBIS retenido"), ("income_tax", "ISR retenido")],
        string="Retención para la DGII",
        help="Marca un impuesto negativo de compras como la retención de ITBIS o de ISR que reporta el comprobante.",
    )

    def _timbro_is_unclassified(self):
        self.ensure_one()
        return (
            not self.timbro_tax_treatment
            and self.timbro_additional_tax == "none"
            and not self.timbro_special_regime_additional_code
            and not self.timbro_withholding
        )

    @api.constrains(
        "timbro_tax_treatment",
        "timbro_additional_tax",
        "timbro_special_regime_additional_code",
        "timbro_withholding",
    )
    def _check_timbro_tax_classification(self):
        if any(
            tax.timbro_withholding
            and (
                tax.timbro_tax_treatment
                or tax.timbro_additional_tax != "none"
                or tax.timbro_special_regime_additional_code
            )
            for tax in self
        ):
            raise ValidationError(self.env._("Una retención no puede ser también impuesto base ni impuesto adicional."))
        if any(tax.timbro_additional_tax != "none" and tax.timbro_tax_treatment for tax in self):
            raise ValidationError(
                self.env._("Un impuesto adicional no puede tener también tratamiento de impuesto base.")
            )
        if any(tax.timbro_special_regime_additional_code and tax.timbro_tax_treatment for tax in self):
            raise ValidationError(
                self.env._(
                    "Un impuesto adicional del Comprobante para Regímenes Especiales (E44) no puede tener también "
                    "tratamiento de impuesto base."
                )
            )

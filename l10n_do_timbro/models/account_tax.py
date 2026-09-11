# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import _, api, fields, models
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
        string="Tratamiento fiscal Timbro",
        help="Solo establece el mapeo de origen; este conector no calcula las reglas fiscales dominicanas.",
    )
    timbro_additional_tax = fields.Selection(
        [("none", "Impuesto fiscal base"), ("legal_tip", "Propina legal")],
        string="Impuesto adicional Timbro",
        default="none",
        help="Clasifica una propina legal por separado del tratamiento ITBIS base de la línea.",
    )
    timbro_special_regime_additional_code = fields.Selection(
        [(code, code) for code in ("001", "002", "003", "004", "005")],
        string="Código de impuesto adicional E44",
        help="Código oficial explícito de otro impuesto adicional del Tipo 44. Es independiente de la clasificación común de propina legal.",
    )

    @api.constrains("timbro_tax_treatment", "timbro_additional_tax", "timbro_special_regime_additional_code")
    def _check_timbro_tax_classification(self):
        if any(tax.timbro_additional_tax != "none" and tax.timbro_tax_treatment for tax in self):
            raise ValidationError(_("A Timbro additional tax cannot also have a base tax treatment."))
        if any(tax.timbro_special_regime_additional_code and tax.timbro_tax_treatment for tax in self):
            raise ValidationError(_("An E44 additional tax cannot also have a base tax treatment."))

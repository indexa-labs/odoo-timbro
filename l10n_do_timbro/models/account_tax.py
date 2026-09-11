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
            ("zero_rated", "Zero rated"),
            ("exempt", "Exempt"),
            ("non_billable", "Non-billable"),
        ],
        string="Timbro tax treatment",
        help="Explicit source mapping only; this connector does not calculate Dominican tax rules.",
    )
    timbro_additional_tax = fields.Selection(
        [("none", "Base fiscal tax"), ("legal_tip", "Legal tip")],
        string="Timbro additional tax",
        default="none",
        help="Classify a legal-tip tax separately from the line's base ITBIS treatment.",
    )
    timbro_special_regime_additional_code = fields.Selection(
        [(code, code) for code in ("001", "002", "003", "004", "005")],
        string="E44 additional-tax code",
        help="Explicit official Type 44 other-additional-tax code. This is separate from the common legal-tip classification.",
    )

    @api.constrains("timbro_tax_treatment", "timbro_additional_tax", "timbro_special_regime_additional_code")
    def _check_timbro_tax_classification(self):
        if any(tax.timbro_additional_tax != "none" and tax.timbro_tax_treatment for tax in self):
            raise ValidationError(_("A Timbro additional tax cannot also have a base tax treatment."))
        if any(tax.timbro_special_regime_additional_code and tax.timbro_tax_treatment for tax in self):
            raise ValidationError(_("An E44 additional tax cannot also have a base tax treatment."))

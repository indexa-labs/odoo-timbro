# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models

WITHHOLDING_PRESETS = {
    "ret_100_tax_security": "itbis",
    "ret_100_tax_nonprofit": "itbis",
    "ret_100_tax_person": "itbis",
    "ret_30_tax_moral": "itbis",
    "ret_30_tax_freelance": "itbis",
    "ret_75_tax_nonformal": "itbis",
    "ret_15_income_person": "income_tax",
    "ret_15_income_rent": "income_tax",
    "ret_10_income_dividend": "income_tax",
    "ret_3_income_person": "income_tax",
    "ret_2_income_transfer": "income_tax",
    "ret_27_income_remittance": "income_tax",
}


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_do_final_consumer_partner_id = fields.Many2one(
        "res.partner",
        string="Consumidor final",
        readonly=True,
        copy=False,
        help="Contacto sin RNC para facturas de consumo y ventas del punto de venta.",
    )

    def _timbro_apply_presets(self):
        for company in self.filtered(lambda record: record.account_fiscal_country_id.code == "DO"):
            company._timbro_preset_withholdings()
            company._timbro_ensure_final_consumer()

    def _timbro_preset_withholdings(self):
        self.ensure_one()
        ChartTemplate = self.env["account.chart.template"].with_company(self)
        for xmlid, withholding in WITHHOLDING_PRESETS.items():
            tax = ChartTemplate.ref(xmlid, raise_if_not_found=False)
            if tax and tax._l10n_do_fiscal_is_unclassified():
                tax.l10n_do_withholding = withholding

    def _timbro_ensure_final_consumer(self):
        self.ensure_one()
        if not self.l10n_do_final_consumer_partner_id:
            self.l10n_do_final_consumer_partner_id = self.env["res.partner"].create(
                {
                    "name": "Consumidor final",
                    "company_id": self.id,
                }
            )


class AccountChartTemplate(models.AbstractModel):
    _inherit = "account.chart.template"

    def _post_load_data(self, template_code, company, template_data):
        result = super()._post_load_data(template_code, company, template_data)
        (company or self.env.company)._timbro_apply_presets()
        return result

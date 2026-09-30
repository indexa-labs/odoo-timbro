# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models

TAX_TREATMENT_PRESETS = {
    "tax_18_sale": "itbis_18",
    "tax_18_purch": "itbis_18",
    "tax_16_sale": "itbis_16",
    "tax_16_purch": "itbis_16",
    "tax_0_sale": "exempt",
    "tax_0_sale_itbis": "zero_rated",
    "tax_0_purch": "exempt",
}
LEGAL_TIP_TAXES = ("tax_tip_sale",)
WITHHOLDING_PRESETS = {
    "ret_100_tax_security": "itbis",
    "ret_100_tax_nonprofit": "itbis",
    "ret_100_tax_person": "itbis",
    "ret_30_tax_moral": "itbis",
    "ret_30_tax_freelance": "itbis",
    "ret_75_tax_nonformal": "itbis",
    "ret_10_income_person": "income_tax",
    "ret_10_income_rent": "income_tax",
    "ret_10_income_dividend": "income_tax",
    "ret_2_income_person": "income_tax",
    "ret_2_income_transfer": "income_tax",
    "ret_27_income_remittance": "income_tax",
}


class ResCompany(models.Model):
    _inherit = "res.company"

    timbro_final_consumer_partner_id = fields.Many2one(
        "res.partner",
        string="Consumidor final",
        readonly=True,
        copy=False,
        help="Contacto sin RNC para facturas de consumo y ventas del punto de venta.",
    )

    def _localization_use_documents(self):
        self.ensure_one()
        return (
            self.chart_template == "do"
            or self.account_fiscal_country_id.code == "DO"
            or super()._localization_use_documents()
        )

    def _timbro_apply_presets(self):
        for company in self.filtered(lambda record: record.account_fiscal_country_id.code == "DO"):
            company._timbro_enable_journal_documents()
            company._timbro_preset_tax_treatments()
            company._timbro_ensure_final_consumer()

    def _timbro_enable_journal_documents(self):
        self.ensure_one()
        journals = self.env["account.journal"].search(
            [
                ("company_id", "=", self.id),
                ("type", "in", ("sale", "purchase")),
                ("l10n_latam_use_documents", "=", False),
            ]
        )
        in_use = (
            self.env["account.move"]
            .search(
                [
                    ("journal_id", "in", journals.ids),
                    ("posted_before", "=", True),
                ]
            )
            .journal_id
        )
        (journals - in_use).write({"l10n_latam_use_documents": True})

    def _timbro_preset_tax_treatments(self):
        self.ensure_one()
        ChartTemplate = self.env["account.chart.template"].with_company(self)
        for xmlid, treatment in TAX_TREATMENT_PRESETS.items():
            tax = ChartTemplate.ref(xmlid, raise_if_not_found=False)
            if tax and tax._timbro_is_unclassified():
                tax.timbro_tax_treatment = treatment
        for xmlid in LEGAL_TIP_TAXES:
            tax = ChartTemplate.ref(xmlid, raise_if_not_found=False)
            if tax and tax._timbro_is_unclassified():
                tax.timbro_additional_tax = "legal_tip"
        for xmlid, withholding in WITHHOLDING_PRESETS.items():
            tax = ChartTemplate.ref(xmlid, raise_if_not_found=False)
            if tax and tax._timbro_is_unclassified():
                tax.timbro_withholding = withholding

    def _timbro_ensure_final_consumer(self):
        self.ensure_one()
        if not self.timbro_final_consumer_partner_id:
            self.timbro_final_consumer_partner_id = self.env["res.partner"].create(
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

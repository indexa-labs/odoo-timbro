# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_do_final_consumer_partner_id = fields.Many2one(
        "res.partner",
        string="Final consumer",
        readonly=True,
        copy=False,
        help="Contact without an RNC for consumer invoices and point-of-sale sales.",
    )

    def _timbro_apply_presets(self):
        for company in self.filtered(lambda record: record.account_fiscal_country_id.code == "DO"):
            company._timbro_ensure_final_consumer()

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

from odoo import Command
from odoo.addons.l10n_do_fiscal.tests.common import (
    SUN LABS_PAYLOAD,
    directory_response,
    fake_taxpayer_directory,
    payload_response,
)
from odoo.tests import HttpCase, tagged

from .common import dominican_company


@tagged("post_install", "-at_install")
class TimbroSettingsRncTourTests(HttpCase):
    def test_a_company_without_an_rnc_adds_it_on_the_company_form(self):
        _env, company, _journal, _tax = dominican_company(self.env, name="Colmado sin RNC", vat=False)
        self.env.ref("base.user_admin").write({"company_ids": [Command.link(company.id)], "company_id": company.id})
        self.assertEqual(company.timbro_setup_state, "rnc_missing")
        search = directory_response(
            200,
            {"taxpayers": [{"taxId": "133662574", "registeredName": "SUN LABS SRL", "commercialName": "SUN LABS"}]},
        )
        with fake_taxpayer_directory({"search": search, "133662574": payload_response(SUN LABS_PAYLOAD)}):
            self.start_tour("/odoo/action-account.action_account_config", "l10n_do_timbro_settings_rnc", login="admin")
        self.assertRecordValues(company, [{"name": "SUN LABS SRL", "vat": "133662574"}])
        self.assertEqual(company.partner_id.l10n_do_dgii_status, "ACTIVO")
        self.assertEqual(company.timbro_setup_state, "not_connected")

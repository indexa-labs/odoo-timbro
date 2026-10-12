from odoo import Command
from odoo.addons.l10n_do_fiscal.tests.common import (
    SUN LABS_PAYLOAD,
    directory_response,
    fake_taxpayer_directory,
    payload_response,
)
from odoo.tests import HttpCase, tagged

from .common import API_KEY, business, dominican_company, fake_timbro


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


@tagged("post_install", "-at_install")
class TimbroSetupChecklistTourTests(HttpCase):
    def _connected_admin_company(self, **business_values):
        _env, company, _journal, _tax = dominican_company(self.env, name="Colmado con lista")
        self.env.ref("base.user_admin").write({"company_ids": [Command.link(company.id)], "company_id": company.id})
        timbro = self.enterContext(fake_timbro())
        timbro.business = business(**business_values)
        company._timbro_connect(API_KEY)
        return company

    def test_a_business_without_its_certificate_sees_where_to_upload_it(self):
        self._connected_admin_company(
            invoices="pending",
            requirements=[
                {"code": "signing_certificate_required", "owner": "merchant", "blocks": ["invoices"], "mode": "test"},
                {
                    "code": "signing_certificate_required",
                    "owner": "merchant",
                    "blocks": ["invoices"],
                    "mode": "live",
                    "documentTypes": ["E31", "E32"],
                    "errors": [{"code": "signing_certificate_missing", "message": "No certificate."}],
                },
            ],
            live={"E31": ["signing_certificate_missing"], "E32": ["signing_certificate_missing"]},
        )
        self.start_tour(
            "/odoo/action-account.action_account_config", "l10n_do_timbro_checklist_certificate", login="admin"
        )

    def test_a_business_without_sequences_records_them_and_sends_a_test_invoice(self):
        company = self._connected_admin_company(
            requirements=[
                {
                    "code": "sequence_required",
                    "owner": "merchant",
                    "blocks": ["invoices"],
                    "mode": "live",
                    "documentTypes": ["E31", "E32"],
                    "errors": [{"code": "authorization_missing", "message": "No sequence."}],
                }
            ],
            live={"E31": ["authorization_missing"], "E32": ["authorization_missing"]},
        )
        self.start_tour(
            "/odoo/action-account.action_account_config", "l10n_do_timbro_checklist_sequences", login="admin"
        )
        self.assertEqual(company._timbro_integration().invoices_test_invoice["status"], "accepted")

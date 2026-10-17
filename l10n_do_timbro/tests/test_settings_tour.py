from odoo import Command
from odoo.tests import HttpCase, tagged

from .common import business, connect_signed_in, dominican_company, fake_timbro


@tagged("post_install", "-at_install")
class TimbroSetupChecklistTourTests(HttpCase):
    def _connected_admin_company(self, **business_values):
        _env, company, _journal, _tax = dominican_company(self.env, name="Colmado con lista")
        self.env.ref("base.user_admin").write({"company_ids": [Command.link(company.id)], "company_id": company.id})
        timbro = self.enterContext(fake_timbro())
        timbro.business = business(**business_values)
        connect_signed_in(company)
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
                    "errors": [{"code": "sequence_missing", "message": "No sequence."}],
                }
            ],
            live={"E31": ["sequence_missing"], "E32": ["sequence_missing"]},
        )
        self.start_tour(
            "/odoo/action-account.action_account_config", "l10n_do_timbro_checklist_sequences", login="admin"
        )
        self.assertEqual(company._timbro_integration().invoices_test_invoice["status"], "accepted")

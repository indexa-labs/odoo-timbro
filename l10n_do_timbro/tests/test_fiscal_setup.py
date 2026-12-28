# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date
from unittest.mock import patch
from urllib.parse import urlsplit

from freezegun import freeze_time
from odoo import Command
from odoo.exceptions import RedirectWarning
from odoo.tests.common import HttpCase, TransactionCase, tagged

from ..models.setup_progress import setup_progress
from .common import business, connect_signed_in, connect_timbro, dominican_company, fake_timbro


@tagged("post_install", "-at_install")
class TimbroFiscalSetupTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env, cls.company, _journal, _tax = dominican_company(cls.env)

    def test_a_connected_company_is_told_to_change_a_refused_document_to_the_electronic_type(self):
        change_type = "Change the document type to the electronic one."
        day = date(2026, 11, 20)
        self.company.l10n_do_fiscal_ecf_only_from = "2020-01-01"
        self.assertNotIn(change_type, self.company._l10n_do_fiscal_b_series_refusal(day))

        connect_timbro(self.company)
        self.assertIn(change_type, self.company._l10n_do_fiscal_b_series_refusal(day))
        self.env["l10n_do_fiscal.contingency"].create(
            {
                "company_id": self.company.id,
                "contingency_type": "b_series_15d",
                "date_start": "2020-01-02",
                "date_end": "2020-01-16",
                "authority_reference": "OFV total",
            }
        )
        refusal = self.company._l10n_do_fiscal_b_series_refusal(day)
        self.assertIn("covered documents through", refusal)
        self.assertIn(change_type, refusal)

        # A register has no document type to change.
        self.assertNotIn(change_type, self.company._l10n_do_fiscal_b_series_refusal())

    @freeze_time("2026-11-20 16:00:00")
    def test_without_a_date_of_its_own_a_connected_company_is_told_to_change_the_type_too(self):
        self.company.l10n_do_fiscal_ecf_only_from = "2026-11-15"
        connect_timbro(self.company)
        refusal = self.company._l10n_do_fiscal_b_series_refusal(date(2026, 11, 20))
        self.assertIn("From 11/15/2026 this company issues only electronic invoices", refusal)
        self.assertIn("Change the document type to the electronic one.", refusal)

    def test_a_connected_company_with_a_wrong_invoice_date_is_told_only_to_change_the_date(self):
        connect_timbro(self.company)
        self.company.l10n_do_fiscal_ecf_only_from = "2099-12-31"
        refusal = self.company._l10n_do_fiscal_b_series_refusal(date(2100, 1, 1))
        self.assertIn("Change the invoice date", refusal)
        self.assertNotIn("Change the document type", refusal)

    def test_unconnected_setup_points_to_timbro_without_claiming_readiness(self):
        checklist = self.company._l10n_do_fiscal_setup_checklist()
        self.assertEqual(self.company.timbro_setup_heading, "Connect Odoo to Timbro")
        self.assertFalse(self.company.timbro_invoicing_state)
        self.assertFalse(self.company.timbro_integration_id.invoices_setup_checklist)
        self.assertFalse(checklist.l10n_do_fiscal_issues_ecf)
        self.assertFalse(checklist.l10n_do_timbro_setup_einvoicing_state)

    def _connection_step(self):
        checklist = self.company._l10n_do_fiscal_setup_checklist()
        return (
            checklist.l10n_do_timbro_setup_connect_state,
            checklist.l10n_do_timbro_setup_connect_next,
            checklist.l10n_do_timbro_setup_connect_hint,
        )

    @freeze_time("2026-11-10 16:00:00")
    def test_before_its_e_cf_only_date_connecting_is_due_while_the_company_can_invoice(self):
        self.company.l10n_do_fiscal_ecf_only_from = "2026-11-15"
        self.company.invalidate_recordset()
        due = "Connect Odoo to Timbro before 11/15/2026 to issue electronic invoices."
        self.assertEqual(self._connection_step(), ("due", False, due))

        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        authorization = self.env["l10n_do_fiscal.ncf.authorization"].create(
            {
                "company_id": self.company.id,
                "document_type_id": self.env.ref("l10n_do_fiscal.b02_ncf").id,
                "sequence_start": 1,
                "sequence_end": 50,
                "authorized_on": "2026-01-01",
            }
        )
        authorization.action_activate()
        self.company.invalidate_recordset()
        checklist = self.company._l10n_do_fiscal_setup_checklist()
        # The page says the company can invoice with B-series NCFs, so connecting cannot read as missing.
        self.assertEqual(checklist.l10n_do_fiscal_setup_next_step, "done")
        self.assertIn("B-series NCFs through 11/14/2026", checklist.l10n_do_fiscal_setup_ready_message)
        self.assertEqual(self._connection_step(), ("due", False, due))

        # A revoked approval keeps saying why it must connect again.
        connect_timbro(self.company, state="revoked")
        self.company.invalidate_recordset()
        revoked = f"Its approval was removed in Timbro or expired. Connect again. {due}"
        self.assertEqual(self._connection_step(), ("due", False, revoked))

    @freeze_time("2026-11-20 16:00:00")
    def test_from_its_e_cf_only_date_connecting_is_missing_and_comes_first(self):
        self.company.l10n_do_fiscal_ecf_only_from = "2026-11-15"
        self.company.invalidate_recordset()
        self.assertEqual(self._connection_step(), ("missing", True, self.company.timbro_setup_help))
        self.assertIn("Sign in to Timbro", self._connection_step()[2])
        # The localization's own next step stays, so the invoice alert and its tests keep their meaning.
        self.assertEqual(self.company._l10n_do_fiscal_setup_checklist().l10n_do_fiscal_setup_next_step, "company")

        connect_timbro(self.company)
        self.company.invalidate_recordset()
        self.assertEqual(self._connection_step(), ("ready", False, False))

    @freeze_time("2026-11-20 16:00:00")
    def test_from_its_e_cf_only_date_a_first_invoice_leads_to_connecting_not_to_a_contingency(self):
        self.company.l10n_do_fiscal_ecf_only_from = "2026-11-15"
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        self.company.invalidate_recordset()
        checklist = self.company._l10n_do_fiscal_setup_checklist()
        self.assertEqual(
            (checklist.l10n_do_fiscal_setup_next_step, checklist.l10n_do_timbro_setup_connect_next),
            ("numbering", True),
        )
        admin = self.env.ref("base.user_admin")
        admin.company_ids |= self.company
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.env["res.partner"].create({"name": "Cliente"}).id,
                "invoice_line_ids": [Command.create({"name": "Café", "price_unit": 100})],
            }
        )
        alerts = invoice.with_user(admin)._get_alerts()
        self.assertEqual(alerts["l10n_do_fiscal_setup"]["action"]["path"], "dominican-setup")
        self.assertNotIn("l10n_do_fiscal_b_series_date", alerts)

    @freeze_time("2026-11-20 16:00:00")
    def test_from_its_e_cf_only_date_a_company_that_already_invoiced_is_led_to_connecting(self):
        self.company.l10n_do_fiscal_ecf_only_from = "2026-11-15"
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        admin = self.env.ref("base.user_admin")
        admin.company_ids |= self.company
        Move = self.env["account.move"].with_user(admin).with_context(allowed_company_ids=self.company.ids)
        values = {
            "move_type": "out_invoice",
            "partner_id": self.env["res.partner"].create({"name": "Cliente"}).id,
            "invoice_line_ids": [Command.create({"name": "Café", "price_unit": 100})],
        }
        Move.create(values).sudo().posted_before = True
        invoice = Move.create(values)

        alert = invoice._get_alerts()["l10n_do_fiscal_b_series_date"]
        self.assertEqual((alert["action"]["path"], alert["action_text"]), ("dominican-setup", "Set Up Your Company"))
        self.assertIn("Connect Odoo to Timbro to issue electronic invoices.", alert["message"])
        with self.assertRaises(RedirectWarning) as refusal:
            invoice.action_post()
        self.assertEqual(refusal.exception.args[1]["path"], "dominican-setup")

    def test_connection_fills_only_empty_company_details_from_timbro(self):
        company_name = self.company.name
        self.company.write({"street": False, "phone": False, "email": False})
        payload = business()
        payload["legalName"] = "Timbro legal name"
        payload["fiscalDetails"] = {
            "address": "Calle El Conde 101",
            "phone": "809-555-0101",
            "email": "facturacion@example.do",
        }
        self.company._timbro_fill_company_details(payload)

        self.assertEqual(
            (self.company.name, self.company.street, self.company.phone, self.company.email),
            (company_name, "Calle El Conde 101", "809-555-0101", "facturacion@example.do"),
        )
        self.company.street = "Dirección de Odoo"
        payload["fiscalDetails"]["address"] = "Otra dirección de Timbro"
        self.company._timbro_fill_company_details(payload)
        self.assertEqual(self.company.street, "Dirección de Odoo")

    def test_connecting_updates_the_setup_steps_in_the_same_environment(self):
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        checklist = self.company._l10n_do_fiscal_setup_checklist()
        self.assertFalse(checklist.l10n_do_fiscal_issues_ecf)
        self.assertEqual(checklist.l10n_do_fiscal_setup_next_step, "numbering")

        connect_timbro(self.company, invoices_setup_progress=setup_progress(business(), "test"))
        checklist = self.company._l10n_do_fiscal_setup_checklist()
        self.assertTrue(checklist.l10n_do_fiscal_issues_ecf)
        self.assertEqual(checklist.l10n_do_fiscal_setup_next_step, "done")
        self.company._timbro_integration().invoices_status = "unavailable"
        self.assertEqual(self.company._l10n_do_fiscal_setup_checklist().l10n_do_fiscal_setup_next_step, "einvoicing")

    def test_connected_test_mode_shows_test_readiness_and_both_mode_checklists(self):
        connect_timbro(self.company, invoices_setup_progress=setup_progress(business(), "test"))
        self.company.invalidate_recordset()

        self.assertEqual(self.company.timbro_setup_heading, "Connected to Timbro in test mode")
        self.assertEqual(self.company.timbro_invoicing_heading, "Ready to invoice in test mode")
        checklist_html = self.company.timbro_integration_id.invoices_setup_checklist
        self.assertIn("Test mode", checklist_html)
        self.assertIn("Live mode", checklist_html)
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        # Without B-series NCFs: a connected company invoices with e-CF, with no B-series last day.
        setup = self.company._l10n_do_fiscal_setup_checklist()
        self.assertEqual(setup.l10n_do_fiscal_setup_next_step, "done")
        self.assertEqual(setup.l10n_do_timbro_setup_einvoicing_state, "test")
        self.assertEqual(
            setup.l10n_do_fiscal_setup_ready_message,
            "You can make test invoices. They have no fiscal value until you switch to live mode.",
        )

        self.company.timbro_integration_id.mode = "live"
        setup = self.company._l10n_do_fiscal_setup_checklist()
        self.assertEqual(setup.l10n_do_timbro_setup_einvoicing_state, "ready")
        self.assertEqual(setup.l10n_do_fiscal_setup_ready_message, "Your company is ready to invoice")

    def test_unavailable_capability_uses_existing_readiness_and_live_sequence_checklist(self):
        payload = business(invoices="unavailable", live={"E31": ["sequence_missing"]})
        connect_timbro(
            self.company,
            invoices_status="unavailable",
            invoices_setup_progress=setup_progress(payload, "test"),
        )
        self.company.invalidate_recordset()

        self.assertEqual(self.company.timbro_setup_heading, "Connected to Timbro in test mode")
        self.assertEqual(self.company.timbro_invoicing_state, "action_required")
        self.assertEqual(self.company.timbro_invoicing_heading, "Finish the setup in Timbro")
        self.assertIn("Record your e-NCF sequences", self.company.timbro_integration_id.invoices_setup_checklist)
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        setup = self.company._l10n_do_fiscal_setup_checklist()
        self.assertEqual(setup.l10n_do_fiscal_setup_next_step, "einvoicing")
        self.assertEqual(setup.l10n_do_timbro_setup_einvoicing_state, "missing")

    def test_what_timbro_has_pending_reads_in_the_owner_language_after_a_background_refresh(self):
        self.env["res.lang"]._activate_lang("es_DO")
        self.env["ir.module.module"]._load_module_terms(["l10n_do_timbro"], ["es_DO"])
        connect_timbro(self.company)
        # The readiness cron runs without the owner's language.
        self.company.timbro_integration_id.with_context(lang=None)._apply_business(business(invoices="inactive"))
        self.company.invalidate_recordset()

        company = self.company.with_context(lang="es_DO")
        self.assertEqual(company.timbro_invoicing_state, "action_required")
        self.assertEqual(
            company.timbro_invoicing_heading, "Las facturas electrónicas todavía no están activas en Timbro"
        )


@tagged("post_install", "-at_install")
class TimbroSetupPageTests(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        _env, company, _journal, _tax = dominican_company(cls.env)
        admin = cls.env.ref("base.user_admin")
        admin.company_ids |= company
        admin.company_id = company
        admin.lang = "en_US"
        cls.company = company.with_user(admin)

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())

    def test_connecting_from_the_page_returns_to_it(self):
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://erp.example.com")
        self.enterContext(patch.object(self.registry["res.company"], "_timbro_webhook_events", lambda self: []))
        action = self.company.action_l10n_do_timbro_setup_connect()
        callback = urlsplit(self.timbro.approve(action["url"]))

        self.authenticate("admin", "admin")
        response = self.url_open(f"{callback.path}?{callback.query}", allow_redirects=False)
        # The path names the company, which need not be the current one.
        self.assertEqual(
            (response.status_code, response.headers["Location"]), (303, f"/odoo/{self.company.id}/dominican-setup")
        )
        self.env.invalidate_all()
        self.assertEqual(self.company.timbro_setup_state, "connected")

    def test_a_new_owner_connects_first_once_the_company_cannot_use_b_series_ncfs(self):
        self.company.l10n_do_fiscal_ecf_only_from = "2020-01-01"
        self.start_tour("/odoo/dominican-setup", "l10n_do_timbro_setup_not_connected", login="admin")

    def test_a_connected_owner_finishes_in_timbro_and_goes_live_from_the_page(self):
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        self.timbro.business = business(invoices="unavailable")
        connect_signed_in(self.company)
        # The owner finishes in Timbro, which approves live mode too.
        self.timbro.business = business(live={})

        self.start_tour("/odoo/dominican-setup", "l10n_do_timbro_setup_finish_in_timbro", login="admin")
        self.assertEqual(self.company.timbro_integration_id.mode, "live")

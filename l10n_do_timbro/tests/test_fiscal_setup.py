# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date

from freezegun import freeze_time
from odoo.tests.common import TransactionCase, tagged

from ..models.setup_progress import setup_progress
from .common import business, connect_timbro, dominican_company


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
        self.company.write(
            {"l10n_do_fiscal_contingency_start": "2020-01-02", "l10n_do_fiscal_contingency_reference": "OFV total"}
        )
        refusal = self.company._l10n_do_fiscal_b_series_refusal(day)
        self.assertIn("covered documents through", refusal)
        self.assertIn(change_type, refusal)

        # A register has no document type to change.
        self.assertNotIn(change_type, self.company._l10n_do_fiscal_b_series_refusal())

    @freeze_time("2026-11-20 16:00:00")
    def test_without_a_date_of_its_own_a_connected_company_is_told_to_change_the_type_too(self):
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
        self.assertEqual(self.company.timbro_setup_heading, "Connect Odoo to Timbro")
        self.assertFalse(self.company.timbro_invoicing_state)
        self.assertFalse(self.company.timbro_setup_checklist)
        self.assertFalse(self.company.l10n_do_fiscal_issues_ecf)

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
        self.assertFalse(self.company.l10n_do_fiscal_issues_ecf)
        self.assertEqual(self.company.l10n_do_fiscal_setup_next_step, "numbering")

        connect_timbro(self.company, invoices_setup_progress=setup_progress(business(), "test"))
        self.assertTrue(self.company.l10n_do_fiscal_issues_ecf)
        self.assertEqual(self.company.l10n_do_fiscal_setup_next_step, "done")
        self.company._timbro_integration().invoices_status = "unavailable"
        self.assertEqual(self.company.l10n_do_fiscal_setup_next_step, "einvoicing")

    def test_connected_test_mode_shows_test_readiness_and_both_mode_checklists(self):
        connect_timbro(self.company, invoices_setup_progress=setup_progress(business(), "test"))
        self.company.invalidate_recordset()

        self.assertEqual(self.company.timbro_setup_heading, "Connected to Timbro in test mode")
        self.assertEqual(self.company.timbro_invoicing_heading, "Ready to invoice in test mode")
        self.assertIn("Test mode", self.company.timbro_setup_checklist)
        self.assertIn("Live mode", self.company.timbro_setup_checklist)
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        # Without B-series NCFs: a connected company invoices with e-CF, with no B-series last day.
        self.assertEqual(self.company.l10n_do_fiscal_setup_next_step, "done")
        self.assertEqual(self.company.l10n_do_fiscal_setup_ready_message, "Your company is ready to invoice")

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
        self.assertIn("Record your e-NCF sequences", self.company.timbro_setup_checklist)
        self.company.partner_id.l10n_do_fiscal_tax_regime = "ordinary"
        self.assertEqual(self.company.l10n_do_fiscal_setup_next_step, "einvoicing")

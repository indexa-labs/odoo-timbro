# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo.tests.common import TransactionCase, tagged

from ..models.setup_progress import setup_progress
from .common import business, connect_timbro, dominican_company


@tagged("post_install", "-at_install")
class TimbroFiscalSetupTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env, cls.company, _journal, _tax = dominican_company(cls.env)
        cls.setup = cls.env["l10n_do_fiscal.setup"].create({"company_id": cls.company.id})

    def test_unconnected_setup_points_to_timbro_without_claiming_readiness(self):
        self.assertEqual(self.setup.timbro_setup_heading, "Connect Odoo to Timbro")
        self.assertFalse(self.setup.timbro_invoicing_state)
        self.assertFalse(self.setup.timbro_setup_checklist)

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

    def test_connected_test_mode_shows_test_readiness_and_both_mode_checklists(self):
        connect_timbro(self.company, invoices_setup_progress=setup_progress(business(), "test"))
        self.setup.invalidate_recordset()

        self.assertEqual(self.setup.timbro_setup_heading, "Connected to Timbro in test mode")
        self.assertEqual(self.setup.timbro_invoicing_heading, "Ready to invoice in test mode")
        self.assertIn("Test mode", self.setup.timbro_setup_checklist)
        self.assertIn("Live mode", self.setup.timbro_setup_checklist)

    def test_unavailable_capability_uses_existing_readiness_and_live_sequence_checklist(self):
        payload = business(invoices="unavailable", live={"E31": ["sequence_missing"]})
        connect_timbro(
            self.company,
            invoices_status="unavailable",
            invoices_setup_progress=setup_progress(payload, "test"),
        )
        self.setup.invalidate_recordset()

        self.assertEqual(self.setup.timbro_setup_heading, "Connected to Timbro in test mode")
        self.assertEqual(self.setup.timbro_invoicing_state, "action_required")
        self.assertEqual(self.setup.timbro_invoicing_heading, "Finish the setup in Timbro")
        self.assertIn("Record your e-NCF sequences", self.setup.timbro_setup_checklist)

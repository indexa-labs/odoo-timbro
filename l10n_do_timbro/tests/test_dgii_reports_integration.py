# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date
from unittest.mock import patch

from odoo import Command
from odoo.tests.common import TransactionCase, tagged

from .common import business, connect_signed_in, dominican_company, fake_timbro, problem


@tagged("post_install", "-at_install")
class TimbroDgiiReportsIntegrationTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env, cls.company, cls.journal, cls.tax = dominican_company(cls.env)
        cls.buyer = cls.env["res.partner"].create(
            {"name": "Cliente con RNC", "vat": "101010101", "country_id": cls.env.ref("base.do").id}
        )

    def setUp(self):
        super().setUp()
        if "l10n_do_dgii_reports.declaration" not in self.env:
            self.skipTest("l10n_do_dgii_reports is not installed")
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        connect_signed_in(self.company)

    def _post_e31(self, amount):
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": self.buyer.id,
                "invoice_date": date(2026, 10, 15),
                "invoice_line_ids": [
                    Command.create({"name": "Servicio", "quantity": 1, "price_unit": amount, "tax_ids": self.tax.ids})
                ],
            }
        )
        move.action_post()
        return move

    def _drain(self):
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

    def test_unmocked_eligibility_routes_real_timbro_moves_in_dgii_reports(self):
        test_sale = self._post_e31(9000)
        self._drain()
        self.assertEqual((test_sale.timbro_mode, test_sale.timbro_invoice_status), ("test", "accepted"))

        self.timbro.businesses[self.company.vat] = business(rnc=self.company.vat, live={})
        self.company._timbro_switch_to_live()

        accepted_sale = self._post_e31(10000)
        self._drain()

        self.timbro.invoice_overrides = {"status": "authorityRejected"}
        rejected_sale = self._post_e31(7000)
        self._drain()
        self.timbro.invoice_overrides = {}

        self.timbro.refusal = problem(422, "validation_failed")
        blocked_sale = self._post_e31(4000)
        self._drain()
        self.timbro.refusal = None

        self.assertEqual(test_sale._l10n_do_dgii_report_eligibility(), ("exclude", "test_mode"))
        self.assertEqual(accepted_sale._l10n_do_dgii_report_eligibility(), ("include", None))
        self.assertEqual(rejected_sale._l10n_do_dgii_report_eligibility(), ("exclude", "authority_rejected"))
        self.assertEqual(blocked_sale._l10n_do_dgii_report_eligibility(), ("unresolved", "blocked"))

        stream = self.env["l10n_do_dgii_reports.event.streams"].document_stream(
            self.company, date(2026, 10, 1), date(2026, 10, 31)
        )
        self.assertEqual(stream["sales_moves"], accepted_sale)

        declaration = self.env["l10n_do_dgii_reports.declaration"].create(
            {
                "company_id": self.company.id,
                "period_year": 2026,
                "period_month": "10",
                "declaration_type": "it1",
            }
        )
        declaration.action_generate()
        self.assertEqual(declaration.state, "draft")
        self.assertIn(f"unresolved_ecf_{blocked_sale.id}", declaration.actionable_errors)
        self.assertEqual(declaration.actionable_errors[f"unresolved_ecf_{blocked_sale.id}"]["level"], "danger")
        anexo_a_01 = declaration.return_line_ids.filtered(lambda line: line.code == "ANEXO_A_01")
        self.assertAlmostEqual(anexo_a_01.amount, 10000.0, places=2)
        self.assertEqual(anexo_a_01.quantity, 1)

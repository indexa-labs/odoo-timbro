from unittest.mock import patch

from odoo import Command
from odoo.tests import HttpCase, new_test_user, tagged

from .common import BILLING_KEY, dominican_company, fake_stamp


@tagged("post_install", "-at_install")
class TimbroInvoiceTourTests(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env, cls.company, _journal, tax = dominican_company(cls.env)
        cls.buyer = cls.env["res.partner"].create(
            {"name": "Cliente con RNC", "vat": "101010101", "country_id": cls.env.ref("base.do").id}
        )
        cls.env["product.product"].create({"name": "Café Timbro", "list_price": 100, "taxes_id": tax.ids})
        new_test_user(
            cls.env,
            login="timbro-accountant",
            groups="account.group_account_invoice",
            company_id=cls.company.id,
            company_ids=[Command.set(cls.company.ids)],
        )

    def test_accountant_posts_an_invoice_that_timbro_issues_as_e31(self):
        stamp = self.enterContext(fake_stamp())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        self.company._timbro_connect(BILLING_KEY)

        self.start_tour(
            "/odoo/action-account.action_move_out_invoice_type/new",
            "l10n_do_timbro_invoice_issue",
            login="timbro-accountant",
        )
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

        move = self.env["account.move"].search([("partner_id", "=", self.buyer.id)])
        self.assertEqual(move.state, "posted")
        self.assertEqual([request["type"] for request in stamp.created], ["E31"])
        self.assertEqual(move.name, "E310000000001")

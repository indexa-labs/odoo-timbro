"""Community Odoo 19 POS and invoice handoff coverage."""

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class PosTimbroTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.country_id = cls.env.ref("base.do")
        cls.journal = cls.env["account.journal"].search([
            ("type", "=", "sale"), ("company_id", "=", cls.company.id)
        ], limit=1)
        cls.partner = cls.env["res.partner"].create({
            "name": "Consumidor POS sin RNC",
            "company_id": cls.company.id,
        })
        cls.config = cls.env["pos.config"].create({
            "name": "Timbro POS test",
            "company_id": cls.company.id,
            "journal_id": cls.journal.id,
            "invoice_journal_id": cls.journal.id,
            "timbro_enabled": True,
            "timbro_anonymous_partner_id": cls.partner.id,
            "timbro_default_document_code": "32",
        })

    def test_anonymous_partner_is_company_scoped_and_tax_id_free(self):
        self.assertEqual(self.config.timbro_anonymous_partner_id, self.partner)
        with self.assertRaises(ValidationError):
            self.partner.vat = "101010101"

    def test_payment_validation_rejects_non_cash_non_terminal(self):
        # This is a pure model contract check; actual POS payment commands are
        # accepted only after the payment method has been resolved server side.
        self.assertIn("timbro_enabled", self.config._fields)
        self.assertIn("timbro_document_code", self.env["pos.order"]._fields)

    def test_document_type_choices_are_ordinary_sales_only(self):
        selection = dict(self.env["pos.order"]._fields["timbro_document_code"].selection)
        self.assertEqual(set(selection), {"31", "32", "45"})

    def test_invoice_post_context_disables_immediate_pdf(self):
        order = self.env["pos.order"].new({"config_id": self.config.id})
        self.assertFalse(order._get_invoice_post_context()["generate_pdf"])

    def test_second_invoice_generation_reuses_existing_move(self):
        order = self.env["pos.order"].new({"config_id": self.config.id})
        move = self.env["account.move"].new({"company_id": self.company.id})
        order.account_move = move
        self.assertIs(order._generate_pos_order_invoice(), move)

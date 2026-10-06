"""Browser tours for the Timbro POS on Odoo 20."""

from unittest.mock import patch

from odoo.addons.l10n_do_timbro.tests.common import fake_timbro
from odoo.tests import tagged

from .common import TimbroPosTourCommon, fake_checkout


@tagged("post_install", "-at_install")
class PosTimbroTourTests(TimbroPosTourCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.timbro_config = cls._create_timbro_config("Caja Timbro", "TCSH")
        cls.checkout_method = cls.env["pos.payment.method"].create(
            {
                "name": "Timbro Checkout",
                "type": "bank",
                "payment_method_type": "external_qr",
                "payment_provider": "timbro",
                "journal_id": cls.bank_journal.id,
            }
        )
        cls.timbro_config.write({"payment_method_ids": [(4, cls.checkout_method.id)]})

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))

    def _issued_sale(self):
        order = self.env["pos.order"].search([("config_id", "=", self.timbro_config.id)])
        self.assertEqual(len(order), 1)
        self.assertIn(order.state, ("paid", "done"))
        self.assertEqual(order.partner_id, self.anonymous)
        # Every Dominican sale is invoiced, also an anonymous one.
        self.assertEqual(order.account_move.partner_id, self.anonymous)
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()
        self.assertEqual(
            [(request["type"], request["expectedTotals"]["total"]) for request in self.timbro.created],
            [("E32", "118.00")],
        )
        self.assertEqual(order.timbro_receipt_fiscal_number, "E320000000001")
        return order

    def test_cashier_cash_sale_is_invoiced_as_e32_to_the_final_consumer(self):
        self.start_pos_tour("pos_timbro_cash_sale", pos_config=self.timbro_config)
        self._issued_sale()

    def test_cashier_collects_with_checkout_and_the_sale_is_issued_as_e32(self):
        checkout = self.enterContext(fake_checkout())
        self.start_pos_tour("pos_timbro_checkout_payment", pos_config=self.timbro_config)
        order = self._issued_sale()

        payment = order.payment_ids
        self.assertEqual(payment.payment_method_id, self.checkout_method)
        self.assertEqual(payment.amount, 118)
        self.assertRegex(
            checkout.payments[payment.transaction_id]["paymentReference"], rf"^odoo-pos-{payment.uuid}-\d+$"
        )
        self.assertEqual(checkout.payments[payment.transaction_id]["amount"], {"currency": "DOP", "value": "118.00"})
        self.assertEqual(checkout.payments[payment.transaction_id]["tax"], {"includedAmount": "18.00"})

    def test_cashier_cancels_a_checkout_payment_and_no_sale_is_recorded(self):
        checkout = self.enterContext(fake_checkout(statuses=("requires_customer_action",)))
        self.start_pos_tour("pos_timbro_checkout_cancel", pos_config=self.timbro_config)

        self.assertEqual(len(checkout.payments), 1)
        self.assertEqual(checkout.canceled, set(checkout.payments))
        self.assertFalse(
            self.env["pos.order"].search([("config_id", "=", self.timbro_config.id), ("state", "!=", "draft")])
        )

    def test_cashier_chooses_the_fiscal_document_and_returns_a_sale(self):
        self.start_pos_tour("pos_timbro_fiscal_documents", pos_config=self.timbro_config)
        orders = self.env["pos.order"].search([("config_id", "=", self.timbro_config.id)], order="id")
        self.assertEqual(orders.partner_id, self.anonymous | self.rnc_customer)
        self.assertEqual(
            [(order.l10n_do_document_code, order.account_move.l10n_latam_document_type_id.code) for order in orders],
            [("32", "32"), ("31", "31"), ("45", "45")],
        )
        government = orders[-1]
        self.assertEqual(
            (government.l10n_do_government_entity_kind, government.l10n_do_government_authority_reference),
            ("central_government", "DGII RNC 101850043"),
        )
        # The entity is a fact of the customer, so the next sale does not ask for it.
        self.assertEqual(self.rnc_customer.l10n_do_government_entity_kind, "central_government")

        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.start_pos_tour("pos_timbro_consumer_return", pos_config=self.timbro_config)
        credit_note = (
            self.env["pos.order"]
            .search([("config_id", "=", self.timbro_config.id), ("is_refund", "=", True)])
            .account_move
        )
        self.assertEqual((credit_note.move_type, credit_note.reversed_entry_id), ("out_refund", orders[0].account_move))
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.assertEqual([request["type"] for request in self.timbro.created], ["E32", "E31", "E45", "E34"])

    def test_cashier_completes_the_customer_before_collecting(self):
        self.start_pos_tour("pos_timbro_buyer_details", pos_config=self.timbro_config)
        self.assertFalse(
            self.env["pos.order"].search([("config_id", "=", self.timbro_config.id), ("state", "!=", "draft")])
        )
        self.assertFalse(self.env["res.partner"].search([("vat", "=", "131246796")]))

    def test_quick_pay_waits_for_a_valid_customer(self):
        checkout = self.enterContext(fake_checkout())
        self.start_pos_tour("pos_timbro_quick_pay_buyer_check", pos_config=self.timbro_config)
        self.assertFalse(checkout.payments)

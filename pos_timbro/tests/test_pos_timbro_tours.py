"""Browser tours for the Timbro POS on Odoo 20."""

from unittest.mock import patch

from odoo.addons.l10n_do_timbro.tests.common import fake_stamp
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
                "payment_provider": "timbro_checkout",
                "journal_id": cls.bank_journal.id,
            }
        )
        cls.timbro_config.write({"payment_method_ids": [(4, cls.checkout_method.id)]})
        cls.main_pos_config.company_id.sudo().timbro_payments_key = "sk_test_odoo_native"

    def setUp(self):
        super().setUp()
        self.stamp = self.enterContext(fake_stamp())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))

    def _issued_sale(self):
        order = self.env["pos.order"].search([("config_id", "=", self.timbro_config.id)])
        self.assertEqual(len(order), 1)
        self.assertIn(order.state, ("paid", "done"))
        self.assertEqual(order.partner_id, self.anonymous)
        self.assertFalse(order.account_move)
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()
        self.assertEqual(
            [(request["type"], request["expectedTotals"]["total"]) for request in self.stamp.created],
            [("E32", "118.00")],
        )
        self.assertEqual(order.timbro_receipt_fiscal_number, "E320000000001")
        return order

    def test_cashier_cash_sale_is_issued_as_e32_from_the_order(self):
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

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo.addons.pos_timbro.tests.common import fake_checkout, payment_fixture
from odoo.tests import tagged

from .common import TimbroKioskCommon, paid_checkout


@tagged("post_install", "-at_install")
class TimbroKioskCheckoutTests(TimbroKioskCommon):
    def test_the_qr_charges_the_servers_total_and_the_sale_is_recorded_once_checkout_confirms_it(self):
        checkout = self.enterContext(fake_checkout())
        # The kiosk sent a price of 1.00; the server prices the good at 100.00 plus ITBIS.
        order = self.kiosk_order(price_unit=1)

        shown = self.qr_call("payment", order, payment_method_id=self.checkout_method.id)["result"]

        request = checkout.payments[shown["id"]]
        pending = order.payment_ids
        self.assertEqual(request["sale"]["kind"], "amount")
        self.assertEqual(request["sale"]["amount"], {"currency": "DOP", "value": "118.00"})
        self.assertEqual(request["sale"]["tax"], {"includedAmount": "18.00"})
        self.assertEqual(request["reference"], f"odoo-pos-{order.session_id.id}-{pending.uuid}-1")
        self.assertEqual((pending.payment_status, pending.transaction_id), ("waitingScan", shown["id"]))
        # Checkout waits for the payer, then declines a card; the payer pays the same QR with another.
        first = self.qr_call("payment-status", order)["result"]
        declined = self.qr_call("payment-status", order)["result"]
        self.assertEqual((first["status"], first["paid"]), ("requires_customer_action", False))
        self.assertEqual(declined["lastDecline"]["message"], "The card has insufficient funds.")
        self.assertEqual(order.state, "draft")

        paid = self.qr_call("payment-status", order)["result"]

        self.assertTrue(paid["paid"])
        self.assertEqual(paid["order"]["pos.order"][0]["state"], "paid")
        self.assertEqual(order.state, "paid")
        self.assertEqual((pending.payment_status, pending.amount, order.amount_paid), ("done", 118, 118))

    def test_checkouts_webhook_records_the_sale_after_the_kiosk_moved_on(self):
        checkout = self.enterContext(fake_checkout(statuses=("succeeded",)))
        order = self.kiosk_order()
        shown = self.qr_call("payment", order, payment_method_id=self.checkout_method.id)["result"]
        payment = payment_fixture("succeeded", id=shown["id"], reference=checkout.payments[shown["id"]]["reference"])

        self.kiosk.company_id._timbro_checkout_updated(payment, refund=False)

        self.assertEqual(order.state, "paid")
        self.assertEqual(order.payment_ids.payment_status, "done")

    def test_an_unpaid_qr_records_nothing_and_back_cancels_it(self):
        checkout = self.enterContext(fake_checkout())
        order = self.kiosk_order()
        shown = self.qr_call("payment", order, payment_method_id=self.checkout_method.id)["result"]

        self.assertFalse(self.qr_call("payment-status", order)["result"]["paid"])
        self.assertEqual(self.qr_call("cancel", order)["result"], {"closed": True, "paid": False})

        self.assertIn(shown["id"], checkout.canceled)
        self.assertEqual(order.state, "draft")
        self.assertFalse(order.payment_ids)

    def test_back_after_the_customer_paid_records_the_sale(self):
        self.enterContext(paid_checkout())
        order = self.kiosk_order()
        self.qr_call("payment", order, payment_method_id=self.checkout_method.id)

        result = self.qr_call("cancel", order)["result"]

        self.assertTrue(result["paid"])
        self.assertEqual(order.state, "paid")

    def test_a_new_qr_first_cancels_the_one_the_kiosk_showed(self):
        checkout = self.enterContext(fake_checkout())
        order = self.kiosk_order()
        first = self.qr_call("payment", order, payment_method_id=self.checkout_method.id)["result"]

        second = self.qr_call("payment", order, payment_method_id=self.checkout_method.id)["result"]

        self.assertIn(first["id"], checkout.canceled)
        self.assertEqual(order.payment_ids.transaction_id, second["id"])

    def test_the_kiosk_cannot_report_a_checkout_payment_itself(self):
        self.enterContext(fake_checkout(statuses=("succeeded",)))
        line = {"payment_method_id": self.checkout_method.id, "amount": 118, "transaction_id": "payment_reported"}

        order = self.kiosk_order(amount_total=118, payment_ids=[[0, 0, line]])

        self.assertEqual(order.state, "draft")
        self.assertFalse(order.payment_ids)

    def test_the_routes_need_the_kiosks_token_the_orders_token_and_its_checkout_method(self):
        self.enterContext(fake_checkout())
        order = self.kiosk_order()
        cash = self.env["pos.payment.method"].search([("type", "=", "cash")], limit=1)
        refused = [
            self.kiosk_call(
                "/pos-self-order/timbro/payment",
                access_token="not-the-kiosk",
                order_id=order.id,
                order_access_token=order.access_token,
                payment_method_id=self.checkout_method.id,
            ),
            self.qr_call("payment", order, payment_method_id=cash.id),
            self.kiosk_call(
                "/pos-self-order/timbro/payment-status", order_id=order.id, order_access_token="not-the-order"
            ),
        ]
        self.assertEqual(
            [response["error"]["data"]["name"] for response in refused],
            [
                "werkzeug.exceptions.Unauthorized",
                "werkzeug.exceptions.NotFound",
                "werkzeug.exceptions.NotFound",
            ],
        )
        self.assertFalse(order.payment_ids)

    def test_a_customer_pays_at_the_kiosk_with_a_checkout_qr(self):
        checkout = self.enterContext(fake_checkout())
        self.start_tour(self.kiosk._get_self_order_route(), "pos_self_order_timbro_qr_payment")
        order = self.env["pos.order"].search([("config_id", "=", self.kiosk.id)])
        self.assertEqual(order.state, "paid")
        self.assertEqual(order.payment_ids.transaction_id, next(iter(checkout.payments)))

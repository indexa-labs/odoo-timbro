# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from copy import deepcopy
from unittest.mock import patch

from odoo import fields
from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon
from odoo.addons.timbro.tests.common import connect_timbro
from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import DECLINED_ATTEMPT, fake_checkout, payment_fixture, refund_fixture

SALE_LINE_UUID = "5f0c6e2a-7d1b-4b8e-9a3c-2f4d6e8a0b1c"
RETURN_LINE_UUID = "8a1d2c3b-4e5f-4a6b-8c7d-9e0f1a2b3c4d"


@tagged("post_install", "-at_install")
class PosTimbroCheckoutTests(TestPointOfSaleHttpCommon):
    """Timbro Checkout on a peso register with no fiscal series, so no e-CF add-on takes part."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.main_pos_config.company_id
        dop = cls.env.ref("base.DOP")
        dop.active = True
        company.currency_id = dop
        tax_group = cls.env["account.tax.group"].create(
            {"name": "POS Checkout ITBIS", "company_id": company.id, "country_id": company.account_fiscal_country_id.id}
        )
        cls.tax = cls.env["account.tax"].create(
            {
                "name": "POS Checkout ITBIS 18",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": company.id,
                "country_id": company.account_fiscal_country_id.id,
                "tax_group_id": tax_group.id,
            }
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Timbro POS good",
                "available_in_pos": True,
                "list_price": 100,
                "company_id": company.id,
                "taxes_id": [(6, 0, cls.tax.ids)],
            }
        )
        connect_timbro(company)
        pricelist = cls.env["product.pricelist"].create({"name": "POS Checkout DOP", "currency_id": dop.id})
        cash_journal = cls.env["account.journal"].create(
            {"name": "Caja Checkout Cash", "type": "cash", "company_id": company.id, "code": "TCHK"}
        )
        cls.cash_method = cls.env["pos.payment.method"].create(
            {"name": "Caja Checkout Cash", "journal_id": cash_journal.id, "type": "cash"}
        )
        cls.checkout_method = cls.env["pos.payment.method"].create(
            {
                "name": "Timbro Checkout",
                "type": "bank",
                "payment_method_type": "external_qr",
                "payment_provider": "timbro",
                "journal_id": cls.bank_journal.id,
            }
        )
        cls.config = cls.env["pos.config"].create(
            {
                "name": "Caja Checkout",
                "company_id": company.id,
                "payment_method_ids": [(6, 0, (cls.cash_method | cls.checkout_method).ids)],
                "use_pricelist": True,
                "available_pricelist_ids": [(6, 0, pricelist.ids)],
                "pricelist_id": pricelist.id,
            }
        )

    def _order_data(self, session, payment, *, returned_line=None, draft=False):
        """A sale of one product paid with `payment`, or its return when `returned_line` is the sold line."""
        sign = -1 if returned_line else 1
        taxes = self.tax.compute_all(100, self.config.currency_id, 1, product=self.product)
        reference = "pos-checkout-0002" if returned_line else "pos-checkout-0001"
        return {
            "amount_paid": sign * taxes["total_included"],
            "amount_return": 0,
            "amount_tax": sign * (taxes["total_included"] - taxes["total_excluded"]),
            "amount_total": sign * taxes["total_included"],
            "date_order": fields.Datetime.to_string(fields.Datetime.now()),
            "fiscal_position_id": False,
            "pricelist_id": self.config.pricelist_id.id,
            "name": f"Order {reference}",
            # Commands are lists, as the register sends them, so syncing the order again updates its lines.
            "lines": [
                [
                    0,
                    0,
                    {
                        "uuid": f"{reference}-line",
                        "price_unit": 100,
                        "product_id": self.product.id,
                        "price_subtotal": sign * taxes["total_excluded"],
                        "price_subtotal_incl": sign * taxes["total_included"],
                        "qty": sign,
                        "tax_ids": [(6, 0, self.tax.ids)],
                        "refunded_orderline_id": returned_line.id if returned_line else False,
                    },
                ]
            ],
            "partner_id": False,
            "session_id": session.id,
            "payment_ids": [
                [
                    0,
                    0,
                    {
                        "amount": sign * taxes["total_included"],
                        "name": fields.Datetime.to_string(fields.Datetime.now()),
                        **payment,
                    },
                ]
            ],
            "uuid": reference,
            "user_id": self.env.uid,
            "to_invoice": False,
            **({"state": "draft"} if draft else {}),
        }

    def _open_session(self, config=None):
        config = config or self.config
        config.open_ui()
        session = config.current_session_id
        session.set_opening_control(0, None)
        return session

    def _return(self):
        return self.env["pos.order"].search([("uuid", "=", "pos-checkout-0002")])

    def _sale_paid_with_checkout(self, session):
        """Record a sale that Checkout confirmed, and return it."""
        created = self.checkout_method.create_timbro_payment(session.id, SALE_LINE_UUID, 1, 118.0, 18.0)
        payment = {
            "payment_method_id": self.checkout_method.id,
            "transaction_id": created["id"],
            "uuid": SALE_LINE_UUID,
        }
        result = self.env["pos.order"].sync_from_ui([self._order_data(session, payment)])
        return self.env["pos.order"].browse(result["pos.order"][0]["id"])

    def _refund_return(self, session, sale):
        """Sync the draft return of `sale` with a pending Checkout line, as the register does, and refund it."""
        pending = {"payment_method_id": self.checkout_method.id, "uuid": RETURN_LINE_UUID, "payment_status": "waiting"}
        self.env["pos.order"].sync_from_ui([self._order_data(session, pending, returned_line=sale.lines, draft=True)])
        return self.checkout_method.create_timbro_refund("pos-checkout-0002", RETURN_LINE_UUID)

    def _return_data(self, session, sale, refund):
        """The return of `sale` once Checkout keeps `refund`, as the register sends it to record the return."""
        payment = {
            "payment_method_id": self.checkout_method.id,
            "transaction_id": refund["id"],
            "uuid": RETURN_LINE_UUID,
            "payment_status": "done",
        }
        return self._order_data(session, payment, returned_line=sale.lines)

    def _assert_checkout_request(self, checkout, payment):
        request = checkout.payments[payment.transaction_id]
        self.assertRegex(request["reference"], rf"^odoo-pos-{payment.session_id.id}-{payment.uuid}-\d+$")
        self.assertEqual(request["sale"]["kind"], "amount")
        self.assertEqual(request["sale"]["amount"], {"currency": "DOP", "value": "118.00"})
        self.assertEqual(request["sale"]["tax"], {"includedAmount": "18.00"})

    def test_cashier_collects_with_checkout_once_the_payer_pays(self):
        checkout = self.enterContext(fake_checkout())
        self.start_pos_tour("pos_timbro_checkout_payment", pos_config=self.config)

        order = self.env["pos.order"].search([("config_id", "=", self.config.id)])
        self.assertEqual(len(order), 1)
        self.assertIn(order.state, ("paid", "done"))
        payment = order.payment_ids
        self.assertEqual(payment.payment_method_id, self.checkout_method)
        self.assertEqual(payment.amount, 118)
        self._assert_checkout_request(checkout, payment)

    def test_cashier_cancels_a_checkout_payment_and_no_sale_is_recorded(self):
        checkout = self.enterContext(fake_checkout(statuses=("requires_customer_action",)))
        self.start_pos_tour("pos_timbro_checkout_cancel", pos_config=self.config)

        self.assertEqual(len(checkout.payments), 1)
        self.assertEqual(checkout.canceled, set(checkout.payments))
        self.assertFalse(self.env["pos.order"].search([("config_id", "=", self.config.id), ("state", "!=", "draft")]))

    def test_a_checkout_line_is_recorded_only_once_checkout_confirms_it(self):
        checkout = self.enterContext(fake_checkout())
        session = self._open_session()
        created = self.checkout_method.create_timbro_payment(session.id, SALE_LINE_UUID, 1, 118.0, 18.0)
        order_data = self._order_data(
            session,
            {"payment_method_id": self.checkout_method.id, "transaction_id": created["id"], "uuid": SALE_LINE_UUID},
        )

        # Checkout first waits for the payer, then a card is declined and the payment keeps waiting: a client
        # reporting success early is refused.
        for _status in ("requires_customer_action", DECLINED_ATTEMPT):
            with self.assertRaises(UserError), self.cr.savepoint():
                self.env["pos.order"].sync_from_ui([deepcopy(order_data)])
        self.assertFalse(self.env["pos.payment"].search([("transaction_id", "=", created["id"])]))

        result = self.env["pos.order"].sync_from_ui([deepcopy(order_data)])
        order = self.env["pos.order"].browse(result["pos.order"][0]["id"])
        self.assertEqual(order.state, "paid")
        self.assertEqual(order.payment_ids.transaction_id, created["id"])
        self._assert_checkout_request(checkout, order.payment_ids)

    def test_a_return_is_recorded_only_once_checkout_keeps_its_refund(self):
        checkout = self.enterContext(
            fake_checkout(statuses=("succeeded",), refund_statuses=("processing", "succeeded"))
        )
        session = self._open_session()
        sale = self._sale_paid_with_checkout(session)
        paid = sale.payment_ids

        with self.assertRaises(UserError):
            # Checkout moves money once it accepts a refund, so it refunds only a line of a return the server holds.
            self.checkout_method.create_timbro_refund("pos-checkout-0002", RETURN_LINE_UUID)
        self.assertFalse(checkout.refunds)
        refund = self._refund_return(session, sale)
        self.assertEqual(
            self.checkout_method.create_timbro_refund("pos-checkout-0002", RETURN_LINE_UUID)["id"],
            refund["id"],
            "sending the line again returns its refund",
        )
        self.assertEqual(
            checkout.refunds[refund["id"]],
            {
                "paymentId": paid.transaction_id,
                "refundReference": f"odoo-pos-refund-{RETURN_LINE_UUID}",
                "amount": {"currency": "DOP", "value": "118.00"},
            },
        )
        return_data = self._return_data(session, sale, refund)

        # Checkout is still processing the refund, so the return waits.
        with self.assertRaises(UserError), self.cr.savepoint():
            self.env["pos.order"].sync_from_ui([deepcopy(return_data)])

        self.env["pos.order"].sync_from_ui([deepcopy(return_data)])
        returned = self._return()
        self.assertEqual(returned.refunded_order_id, sale)
        self.assertRecordValues(returned.payment_ids, [{"amount": -118.0, "transaction_id": refund["id"]}])

    def test_a_refund_checkout_declines_records_no_return(self):
        self.enterContext(fake_checkout(statuses=("succeeded",), refund_statuses=("declined",)))
        session = self._open_session()
        sale = self._sale_paid_with_checkout(session)
        refund = self._refund_return(session, sale)

        with self.assertRaises(UserError):
            self.env["pos.order"].sync_from_ui([self._return_data(session, sale, refund)])

    def test_a_refund_timbro_declines_after_its_review_is_posted_on_the_return(self):
        self.enterContext(fake_checkout(statuses=("succeeded",), refund_statuses=("operator_required",)))
        session = self._open_session()
        sale = self._sale_paid_with_checkout(session)
        refund = self._refund_return(session, sale)
        self.env["pos.order"].sync_from_ui([self._return_data(session, sale, refund)])

        self.config.company_id._timbro_checkout_updated(refund_fixture("declined", id=refund["id"]), refund=True)

        self.assertIn(
            "Timbro did not approve the Checkout refund of this return",
            " ".join(self._return().message_ids.mapped(lambda message: str(message.body))),
        )

    def test_a_checkout_payment_event_reaches_only_the_register_that_sent_it(self):
        checkout = self.enterContext(fake_checkout())
        session = self._open_session()
        other = self.env["pos.config"].create(
            {
                "name": "Caja Checkout 2",
                "company_id": self.config.company_id.id,
                "payment_method_ids": [(6, 0, self.checkout_method.ids)],
                "use_pricelist": True,
                "available_pricelist_ids": [(6, 0, self.config.pricelist_id.ids)],
                "pricelist_id": self.config.pricelist_id.id,
            }
        )
        self._open_session(other)
        created = self.checkout_method.create_timbro_payment(session.id, SALE_LINE_UUID, 1, 118.0, 18.0)
        payment = payment_fixture(id=created["id"], reference=checkout.payments[created["id"]]["reference"])

        with patch.object(self.registry["pos.config"], "_notify", autospec=True) as notify:
            self.config.company_id._timbro_checkout_updated(payment, refund=False)

        notify.assert_called_once_with(self.config, "TIMBRO_CHECKOUT_PAYMENT", {"id": created["id"]})

    def test_cashier_refunds_a_checkout_sale_on_its_return(self):
        checkout = self.enterContext(fake_checkout(statuses=("succeeded",)))
        self.start_pos_tour("pos_timbro_checkout_refund", pos_config=self.config)

        returned = self.env["pos.order"].search([("config_id", "=", self.config.id), ("amount_total", "<", 0)])
        self.assertEqual(len(returned), 1)
        sale = returned.refunded_order_id
        [refund_id] = checkout.refunds
        self.assertEqual(checkout.refunds[refund_id]["paymentId"], sale.payment_ids.transaction_id)
        self.assertRecordValues(returned.payment_ids, [{"amount": -118.0, "transaction_id": refund_id}])

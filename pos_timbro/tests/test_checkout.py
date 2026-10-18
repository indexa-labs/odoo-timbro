# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from copy import deepcopy

from odoo import fields
from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon
from odoo.addons.timbro.tests.common import connect_timbro
from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import DECLINED_ATTEMPT, fake_checkout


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

    def _order_data(self, session, payment):
        taxes = self.tax.compute_all(100, self.config.currency_id, 1, product=self.product)
        return {
            "amount_paid": taxes["total_included"],
            "amount_return": 0,
            "amount_tax": taxes["total_included"] - taxes["total_excluded"],
            "amount_total": taxes["total_included"],
            "date_order": fields.Datetime.to_string(fields.Datetime.now()),
            "fiscal_position_id": False,
            "pricelist_id": self.config.pricelist_id.id,
            "name": "Order pos-checkout-0001",
            "lines": [
                (
                    0,
                    0,
                    {
                        "price_unit": 100,
                        "product_id": self.product.id,
                        "price_subtotal": taxes["total_excluded"],
                        "price_subtotal_incl": taxes["total_included"],
                        "qty": 1,
                        "tax_ids": [(6, 0, self.tax.ids)],
                    },
                )
            ],
            "partner_id": False,
            "session_id": session.id,
            "payment_ids": [
                (
                    0,
                    0,
                    {
                        "amount": taxes["total_included"],
                        "name": fields.Datetime.to_string(fields.Datetime.now()),
                        **payment,
                    },
                )
            ],
            "uuid": "pos-checkout-0001",
            "user_id": self.env.uid,
            "to_invoice": False,
        }

    def _assert_checkout_request(self, checkout, payment):
        request = checkout.payments[payment.transaction_id]
        self.assertRegex(request["paymentReference"], rf"^odoo-pos-{payment.uuid}-\d+$")
        self.assertEqual(request["amount"], {"currency": "DOP", "value": "118.00"})
        self.assertEqual(request["tax"], {"includedAmount": "18.00"})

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
        self.config.open_ui()
        session = self.config.current_session_id
        session.set_opening_control(0, None)
        line_uuid = "5f0c6e2a-7d1b-4b8e-9a3c-2f4d6e8a0b1c"
        created = self.checkout_method.create_timbro_payment(line_uuid, 1, 118.0, 18.0)
        order_data = self._order_data(
            session,
            {"payment_method_id": self.checkout_method.id, "transaction_id": created["id"], "uuid": line_uuid},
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

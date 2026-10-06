# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from copy import deepcopy
from unittest.mock import patch

from odoo import Command, fields
from odoo.addons.l10n_do_timbro.tests.common import PDF, XML, connect_timbro, fake_timbro
from odoo.addons.point_of_sale.tests.common import CommonPosTest
from odoo.exceptions import UserError
from odoo.tests.common import tagged
from timbro_payments import testing

from .common import DECLINED_ATTEMPT, fake_checkout


@tagged("post_install", "-at_install")
class PosFiscalOriginTests(CommonPosTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company.country_id = cls.env.ref("base.do")
        cls.company.account_fiscal_country_id = cls.env.ref("base.do")
        cls.currency = cls.env.ref("base.DOP")
        cls.currency.active = True
        cls.company.currency_id = cls.currency
        tax_group = cls.env["account.tax.group"].search(
            [
                ("company_id", "=", cls.company.id),
                ("country_id", "=", cls.company.country_id.id),
            ],
            limit=1,
        )
        if not tax_group:
            tax_group = cls.env["account.tax.group"].create(
                {
                    "name": "POS source ITBIS",
                    "company_id": cls.company.id,
                    "country_id": cls.company.country_id.id,
                }
            )
        cls.tax_account = cls.company_data["default_account_tax_sale"]
        tax_repartition_lines = [
            Command.create({"repartition_type": "base"}),
            Command.create(
                {
                    "repartition_type": "tax",
                    "account_id": cls.tax_account.id,
                }
            ),
        ]
        cls.tax = cls.env["account.tax"].create(
            {
                "name": "POS source ITBIS 18",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": cls.company.id,
                "tax_group_id": tax_group.id,
                "l10n_do_fiscal_tax_treatment": "itbis_18",
                "invoice_repartition_line_ids": tax_repartition_lines,
                "refund_repartition_line_ids": tax_repartition_lines,
            }
        )
        cls.anonymous = cls.env["res.partner"].create(
            {
                "name": "POS final consumer",
                "company_id": cls.company.id,
            }
        )
        cls.company.l10n_do_final_consumer_partner_id = cls.anonymous
        cls.pricelist = cls.env["product.pricelist"].create(
            {
                "name": "POS source DOP",
                "currency_id": cls.currency.id,
            }
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "POS source product",
                "is_storable": True,
                "available_in_pos": True,
                "list_price": 100,
                "standard_price": 10,
                "company_id": cls.company.id,
                "taxes_id": [(6, 0, cls.tax.ids)],
            }
        )
        cls.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "vat": "131793916",
                "phone": "809-555-0100",
                "email": "pos-source@example.com",
                "website": "https://pos-source.example",
            }
        )
        connect_timbro(cls.company)
        cash_journal = cls.company_data["default_journal_cash"].copy(
            default={
                "name": "POS source cash",
                "code": "PSRC",
            }
        )
        cls.cash_method = cls.cash_payment_method.copy(
            default={
                "name": "POS source cash",
                "journal_id": cash_journal.id,
            }
        )
        cls.checkout_method = cls.env["pos.payment.method"].create(
            {
                "name": "Timbro Checkout",
                "type": "bank",
                "payment_method_type": "external_qr",
                "payment_provider": "timbro",
                "journal_id": cls.company_data["default_journal_bank"].id,
                "company_id": cls.company.id,
            }
        )
        cls.config = cls.env["pos.config"].create(
            {
                "name": "POS fiscal source",
                "company_id": cls.company.id,
                "payment_method_ids": [(6, 0, (cls.cash_method | cls.checkout_method).ids)],
                "use_pricelist": True,
                "available_pricelist_ids": [(6, 0, cls.pricelist.ids)],
                "pricelist_id": cls.pricelist.id,
                "l10n_do_pos_fiscal_family": "e",
            }
        )

    def _open_session(self):
        self.config.open_ui()
        session = self.config.current_session_id
        session.set_opening_control(0, None)
        self.assertEqual(session.state, "opened")
        return session

    def _ui_order_data(self, uuid, *, to_invoice=False, payment=None):
        price_unit = self.pricelist._get_product_price(self.product, 1)
        tax_values = self.tax.compute_all(
            price_unit,
            self.currency,
            1,
            product=self.product,
            partner=self.anonymous,
        )
        line = (
            0,
            0,
            {
                "id": 1,
                "price_unit": price_unit,
                "product_id": self.product.id,
                "price_subtotal": tax_values["total_excluded"],
                "price_subtotal_incl": tax_values["total_included"],
                "qty": 1,
                "tax_ids": [(6, 0, self.tax.ids)],
            },
        )
        payment = (
            0,
            0,
            {
                "amount": tax_values["total_included"],
                "name": fields.Datetime.to_string(fields.Datetime.now()),
                "payment_method_id": self.cash_method.id,
                **(payment or {}),
            },
        )
        return {
            "amount_paid": tax_values["total_included"],
            "amount_return": 0,
            "amount_tax": tax_values["total_included"] - tax_values["total_excluded"],
            "amount_total": tax_values["total_included"],
            "date_order": fields.Datetime.to_string(fields.Datetime.now()),
            "fiscal_position_id": self.config.default_fiscal_position_id.id,
            "pricelist_id": self.config.pricelist_id.id,
            "name": f"Order {uuid}",
            "lines": [line],
            "partner_id": False,
            "session_id": self.pos_session.id,
            "payment_ids": [payment],
            "uuid": uuid,
            "user_id": self.env.uid,
            "to_invoice": to_invoice,
            "l10n_do_document_code": "32",
        }

    def test_resynced_paid_e32_order_is_issued_once_from_the_order(self):
        timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        self.pos_session = self._open_session()
        order_data = self._ui_order_data("pos-origin-e32-0001")

        first = self.env["pos.order"].sync_from_ui([deepcopy(order_data)])
        second = self.env["pos.order"].sync_from_ui([deepcopy(order_data)])
        order = self.env["pos.order"].browse(first["pos.order"][0]["id"])
        self.assertEqual(second["pos.order"][0]["id"], order.id)
        self.assertEqual(order.state, "paid")
        self.assertFalse(order.account_move)

        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

        self.assertEqual([request["type"] for request in timbro.created], ["E32"])
        self.assertEqual(order.timbro_fiscal_state, "fiscal_issued")
        self.assertEqual(order.timbro_receipt_fiscal_number, "E320000000001")
        files = (
            self.env["ir.attachment"]
            .sudo()
            .search([("res_model", "=", "pos.order"), ("res_id", "=", order.id), ("timbro_file_kind", "!=", False)])
        )
        self.assertEqual(
            {file.timbro_file_kind: file.raw.content for file in files},
            {"xml": XML, "pdf": PDF},
        )
        receipt = str(order.order_receipt_generate_html())
        self.assertIn(">Ab3+9z</span>", receipt)
        self.assertIn(">01-10-2026 08:00:00</span>", receipt)
        self.assertIn('alt="DGII QR code"', receipt)

    def test_a_declined_attempt_leaves_the_checkout_payment_open_with_its_decline(self):
        checkout = self.enterContext(fake_checkout(statuses=("requires_customer_action", DECLINED_ATTEMPT)))
        created = self.checkout_method.create_timbro_payment("5f0c6e2a-7d1b-4b8e-9a3c-2f4d6e8a0b1d", 1, 118.0, 18.0)

        self.assertEqual(checkout.payments[created["id"]]["expiresAfterSeconds"], 600)
        self.assertIsNone(self.checkout_method.get_timbro_payment(created["id"])["lastDecline"])
        declined = self.checkout_method.get_timbro_payment(created["id"])
        self.assertEqual(declined["status"], "requires_customer_action")
        self.assertEqual(declined["lastDecline"], testing.payment(declined=True)["lastDecline"])

    def test_a_checkout_line_is_recorded_only_once_checkout_confirms_it(self):
        checkout = self.enterContext(fake_checkout())
        self.pos_session = self._open_session()
        line_uuid = "5f0c6e2a-7d1b-4b8e-9a3c-2f4d6e8a0b1c"
        created = self.checkout_method.create_timbro_payment(line_uuid, 1, 118.0, 18.0)
        order_data = self._ui_order_data(
            "pos-origin-checkout-0001",
            payment={"payment_method_id": self.checkout_method.id, "transaction_id": created["id"], "uuid": line_uuid},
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
        self.assertEqual(checkout.payments[created["id"]]["paymentReference"], f"odoo-pos-{line_uuid}-1")
        self.assertEqual(checkout.payments[created["id"]]["amount"], {"currency": "DOP", "value": "118.00"})
        self.assertEqual(checkout.payments[created["id"]]["tax"], {"includedAmount": "18.00"})

"""Browser tours for the Timbro POS on Odoo 20."""

import json
from unittest.mock import patch

from odoo.tests import tagged

from .common import TimbroPosTourCommon


@tagged("post_install", "-at_install")
class PosTimbroTourTests(TimbroPosTourCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.timbro_config = cls._create_timbro_config("Caja Timbro", "TCSH")
        cls.card_method = cls.bank_payment_method.copy(default={"name": "Tarjeta"})
        cls.timbro_config.write({"payment_method_ids": [(4, cls.card_method.id)]})
        checkout_method = cls.bank_payment_method.copy(
            default={
                "name": "Cobro con QR",
                "timbro_checkout_dedicated": True,
            }
        )
        cls.checkout_config = cls._create_timbro_config("Caja QR", "TQRC")
        cls.checkout_config.write(
            {
                "payment_method_ids": [(4, checkout_method.id)],
                "checkout_enabled": True,
                "checkout_merchant_account_id": "merchant_account_test",
                "checkout_payment_method_id": checkout_method.id,
                "checkout_allow_tips": False,
            }
        )
        company = cls.main_pos_config.company_id
        exempt = cls.env["account.tax"].create(
            {
                "name": "POS Timbro exento",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": company.id,
                "tax_group_id": cls.timbro_tax.tax_group_id.id,
                "l10n_do_fiscal_tax_treatment": "exempt",
            }
        )
        cls.env["product.product"].create(
            {
                "name": "Timbro POS exento",
                "available_in_pos": True,
                "list_price": 100,
                "company_id": company.id,
                "taxes_id": [(6, 0, exempt.ids)],
            }
        )
        zero_rated = cls.env["account.tax"].create(
            {
                "name": "POS Timbro tasa cero",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": company.id,
                "tax_group_id": cls.timbro_tax.tax_group_id.id,
                "l10n_do_fiscal_tax_treatment": "zero_rated",
            }
        )
        cls.env["product.product"].create(
            {
                "name": "Timbro POS tasa cero",
                "available_in_pos": True,
                "list_price": 100,
                "company_id": company.id,
                "taxes_id": [(6, 0, zero_rated.ids)],
            }
        )
        cls.export_customer = cls.env["res.partner"].create(
            {
                "name": "Importadora del Norte",
                "is_company": True,
                "vat": "US-99-1234567",
                "country_id": cls.env.ref("base.us").id,
            }
        )
        cls.special_regime_customer = cls.env["res.partner"].create(
            {
                "name": "Cliente Régimen Especial",
                "vat": "131246796",
                "country_id": company.country_id.id,
                "timbro_e44_buyer_kind": "domestic",
            }
        )

    def _single_order(self, config):
        order = self.env["pos.order"].search([("config_id", "=", config.id)])
        self.assertEqual(len(order), 1)
        self.assertIn(order.state, ("paid", "done"))
        if order.timbro_source_id:
            self.assertFalse(order.is_singly_invoiced)
            source_domain = [("pos_order_id", "=", order.id)]
        else:
            self.assertEqual(order.account_move.state, "posted")
            source_domain = [("move_id", "=", order.account_move.id)]
        self.assertEqual(
            self.env["l10n_do_timbro.outbox"].sudo().search_count(source_domain),
            1,
        )
        return order

    def test_cash_sale_retains_e32_pos_source_and_queues_one_fiscal_document(self):
        self.start_pos_tour("pos_timbro_cash_sale", pos_config=self.timbro_config)
        order = self._single_order(self.timbro_config)
        self.assertEqual(order.timbro_document_code, "32")
        self.assertEqual(order.partner_id, self.anonymous)
        self.assertFalse(order.account_move)
        self.assertTrue(order.payment_ids.filtered("is_change"))
        source = order._timbro_pos_source_outbox()
        request = json.loads(source.payload_json)
        self.assertEqual(request["invoiceReference"], source.source_id)
        self.assertEqual(request["source"], {"id": source.source_id, "version": source.source_version})
        self.assertEqual(request["type"], "E32")
        self.assertEqual(request["currency"], "DOP")
        self.assertNotIn("buyer", request)
        self.assertEqual(
            request["paymentTerms"],
            {"type": "immediate", "allocations": [{"method": "cash", "amount": "118.00"}]},
        )
        self.assertEqual(request["items"][0]["unitPrice"], "100.0000")
        self.assertEqual(request["items"][0]["tax"], {"kind": "itbis_18", "included": False})
        self.assertEqual(
            request["expectedTotals"],
            {"net": "100.00", "tax": "18.00", "total": "118.00", "nonBillable": "0.00"},
        )

    def test_checkout_qr_dialog_reopens_reserved_collection_and_cancels(self):
        collecting = {
            "attemptId": 1,
            "state": "collecting",
            "checkoutUrl": "https://checkout.timbro.example/pay/tour",
            "canCancel": True,
            "isLocked": True,
            "message": "Esperando el pago",
        }
        canceled = {
            "attemptId": 1,
            "state": "canceled",
            "checkoutUrl": False,
            "canCancel": False,
            "isLocked": False,
            "message": "Cobro cancelado. Puedes cobrar otra vez.",
        }
        process_attempt_ids = []

        def process_checkout(_order):
            process_attempt_ids.append(collecting["attemptId"])
            return collecting

        order_class = type(self.env["pos.order"])
        with (
            patch.object(
                order_class,
                "action_timbro_checkout_reserve",
                lambda self: {**collecting, "state": "reserved"},
            ),
            patch.object(order_class, "action_timbro_checkout_process", process_checkout),
            patch.object(order_class, "action_timbro_checkout_cancel", lambda self: canceled),
        ):
            self.start_pos_tour("pos_timbro_checkout_qr", pos_config=self.checkout_config)
        self.assertEqual(process_attempt_ids, [1, 1, 1])

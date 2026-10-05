"""Browser tours for the Timbro POS on Odoo 20."""

import json
from unittest.mock import patch

from odoo import fields
from odoo.tests import tagged
from odoo.tests.common import ChromeBrowser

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

    def test_customer_with_rnc_pays_e31_with_cash_and_manual_card(self):
        self.start_pos_tour("pos_timbro_credit_fiscal_mixed_tenders", pos_config=self.timbro_config)
        order = self._single_order(self.timbro_config)
        self.assertEqual(order.timbro_document_code, "31")
        self.assertEqual(order.partner_id, self.rnc_customer)
        self.assertEqual(order.account_move.l10n_latam_document_type_id.code, "31")
        self.assertEqual(
            order.account_move._timbro_snapshot()["payment_allocations"],
            [{"method": "1", "amount": "100.00"}, {"method": "3", "amount": "18.00"}],
        )

    def test_special_regime_customer_pays_e44_in_cash_without_the_qr_collection(self):
        self.start_pos_tour("pos_timbro_special_regime_cash_sale", pos_config=self.checkout_config)
        order = self._single_order(self.checkout_config)
        self.assertEqual(order.timbro_document_code, "44")
        self.assertEqual(order.partner_id, self.special_regime_customer)
        self.assertEqual(order.timbro_special_regime_basis_kind, "special_law")
        self.assertEqual(order.timbro_special_regime_authority_reference, "Ley 8-90")
        move = order.account_move
        self.assertEqual(move.l10n_latam_document_type_id.code, "44")
        self.assertEqual(move.timbro_special_regime_basis_kind, "special_law")
        self.assertEqual(move.timbro_operation_status, "queued")
        self.assertFalse(order.checkout_attempt_id)

    def test_foreign_customer_pays_e46_in_cash_after_the_register_blocks_a_taxed_line(self):
        self.start_pos_tour("pos_timbro_export_cash_sale", pos_config=self.checkout_config)
        order = self._single_order(self.checkout_config)
        self.assertEqual(order.timbro_document_code, "46")
        self.assertEqual(order.partner_id, self.export_customer)
        self.assertEqual(order.timbro_exporter_kind, "free_zone_business")
        self.assertEqual(order.timbro_export_authority_reference, "CNZFE 123-2026")
        self.assertEqual(order.lines.product_id.name, "Timbro POS tasa cero")
        move = order.account_move
        self.assertEqual(move.l10n_latam_document_type_id.code, "46")
        self.assertEqual(move.timbro_exporter_kind, "free_zone_business")
        self.assertEqual(move.timbro_operation_status, "queued")
        self.assertFalse(order.checkout_attempt_id)

    def test_consumer_sale_at_the_identity_threshold_needs_a_tax_id(self):
        self.start_pos_tour("pos_timbro_consumer_identity_threshold", pos_config=self.timbro_config)
        order = self._single_order(self.timbro_config)
        self.assertEqual(order.amount_total, 250000)
        self.assertEqual(order.partner_id, self.rnc_customer)
        self.assertEqual(order.timbro_document_code, "31")

    def _create_included_products(self, company, prices):
        included = self.timbro_tax.copy(
            {
                "name": "POS Timbro ITBIS 18 incluido",
                "price_include_override": "tax_included",
            }
        )
        self.env["product.product"].create(
            [
                {
                    "name": f"Timbro POS incluido {price} {suffix}",
                    "available_in_pos": True,
                    "list_price": price,
                    "company_id": company.id,
                    "taxes_id": [(6, 0, included.ids)],
                }
                for price, suffixes in prices
                for suffix in suffixes
            ]
        )

    def test_sale_that_a_company_rounding_per_line_would_total_differently_is_blocked_before_payment(self):
        company = self.timbro_config.company_id
        company.tax_calculation_rounding_method = "round_per_line"
        self._create_included_products(company, ((25, "AB"),))
        self.start_pos_tour("pos_timbro_per_line_rounding_is_blocked_before_payment", pos_config=self.timbro_config)
        self.assertFalse(
            self.env["pos.order"].search(
                [
                    ("config_id", "=", self.timbro_config.id),
                    ("state", "in", ("paid", "done")),
                ]
            )
        )

    def test_sale_that_a_company_rounding_per_line_would_total_differently_gets_no_qr(self):
        company = self.checkout_config.company_id
        company.tax_calculation_rounding_method = "round_per_line"
        self._create_included_products(company, ((25, "AB"),))
        reserved = []
        order_class = type(self.env["pos.order"])
        with patch.object(order_class, "action_timbro_checkout_reserve", lambda order: reserved.append(order.id)):
            self.start_pos_tour("pos_timbro_per_line_rounding_refuses_qr", pos_config=self.checkout_config)
        self.assertEqual(reserved, [])

    def _create_fractional_price_product(self, company):
        self.env["product.product"].create(
            {
                "name": "Timbro POS 19.99",
                "available_in_pos": True,
                "list_price": 19.99,
                "company_id": company.id,
                "taxes_id": [(6, 0, self.timbro_tax.ids)],
            }
        )

    def test_a_discounted_price_with_more_than_four_decimals_is_blocked_before_payment(self):
        self._create_fractional_price_product(self.timbro_config.company_id)
        self.start_pos_tour("pos_timbro_inexact_unit_price_is_blocked_before_payment", pos_config=self.timbro_config)
        self.assertFalse(
            self.env["pos.order"].search([("config_id", "=", self.timbro_config.id), ("state", "in", ("paid", "done"))])
        )

    def test_a_discounted_price_with_more_than_four_decimals_gets_no_qr(self):
        self._create_fractional_price_product(self.checkout_config.company_id)
        reserved = []
        order_class = type(self.env["pos.order"])
        with patch.object(order_class, "action_timbro_checkout_reserve", lambda order: reserved.append(order.id)):
            self.start_pos_tour("pos_timbro_inexact_unit_price_refuses_qr", pos_config=self.checkout_config)
        self.assertEqual(reserved, [])

    def test_price_included_carts_that_timbro_reconciles_are_paid_and_sent_tax_inclusive(self):
        company = self.timbro_config.company_id
        company.tax_calculation_rounding_method = "round_globally"
        self._create_included_products(company, ((25, "AB"), (10, "ABC"), (100, "A")))
        self.start_pos_tour("pos_timbro_price_included_carts_are_paid", pos_config=self.timbro_config)
        orders = self.env["pos.order"].search([("config_id", "=", self.timbro_config.id)], order="id")
        self.assertEqual(orders.mapped("amount_total"), [50, 30, 100])
        self.assertEqual(orders.mapped("amount_tax"), [7.63, 4.58, 15.25])
        for order, prices in zip(orders, (["25.0000"] * 2, ["10.0000"] * 3, ["100.0000"]), strict=True):
            outbox = order._timbro_pos_source_outbox()
            self.assertTrue(outbox)
            self.assertFalse(order.account_move)
            self.assertEqual(outbox.state, "pending")
            source = order._timbro_pos_snapshot()
            self.assertEqual(source["amount_tax"], order.amount_tax)
            self.assertEqual(source["amount_total"], order.amount_total)
            request = json.loads(outbox.payload_json)
            self.assertEqual(request["invoiceReference"], outbox.source_id)
            self.assertEqual(request["type"], "E32")
            self.assertEqual(request["currency"], "DOP")
            self.assertEqual([line["unitPrice"] for line in request["items"]], prices)
            self.assertEqual(
                [line["tax"] for line in request["items"]],
                [{"kind": "itbis_18", "included": True}] * len(prices),
            )
            self.assertEqual(
                request["paymentTerms"],
                {"type": "immediate", "allocations": [{"method": "cash", "amount": f"{order.amount_total:.2f}"}]},
            )
            self.assertEqual(
                request["expectedTotals"],
                {
                    "net": f"{order.amount_total - order.amount_tax:.2f}",
                    "tax": f"{order.amount_tax:.2f}",
                    "total": f"{order.amount_total:.2f}",
                    "nonBillable": "0.00",
                },
            )

    def test_missing_refund_range_warns_without_blocking_a_ready_sale(self):
        self._set_numbering_readiness({"34": "action_required"})
        self.start_pos_tour("pos_timbro_readiness_warning", pos_config=self.timbro_config)
        order = self._single_order(self.timbro_config)
        self.assertEqual(order.timbro_document_code, "32")

    def test_missing_sale_range_blocks_cash_and_qr_before_collection(self):
        self._set_numbering_readiness({"32": "action_required"})
        self.start_pos_tour("pos_timbro_sale_readiness_blocked", pos_config=self.checkout_config)
        orders = self.env["pos.order"].search([("config_id", "=", self.checkout_config.id)])
        self.assertFalse(orders.mapped("payment_ids"))
        self.assertFalse(orders.mapped("account_move"))
        self.assertFalse(self.env["pos_timbro.checkout_attempt"].search([("order_id", "in", orders.ids)]))

    def test_register_without_timbro_shows_no_timbro_control(self):
        self.start_pos_tour("pos_timbro_absent_without_timbro")
        order = self.env["pos.order"].search([("config_id", "=", self.main_pos_config.id)])
        self.assertEqual(len(order), 1)
        self.assertFalse(order.timbro_document_code)
        self.assertFalse(order.account_move)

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

    def test_checkout_qr_reopens_the_same_stored_collection_after_page_reload(self):
        attempt_ids = []
        process_attempt_ids = []
        order_class = type(self.env["pos.order"])

        def reserve_checkout(order):
            attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
            if attempt.state == "reserved":
                attempt.with_context(timbro_checkout_internal=True).write(
                    {
                        "state": "collecting",
                        "payment_status": "requires_customer_action",
                        "payment_id": "payment_pos_reload_tour",
                        "checkout_url": "https://checkout.timbro.example/pay/pos-reload-tour",
                        "locked": True,
                    }
                )
            attempt_ids.append(attempt.id)
            return attempt._safe_projection()

        def process_checkout(order):
            attempt = order._timbro_checkout_active_attempt() or order.checkout_attempt_id
            process_attempt_ids.append(attempt.id)
            return attempt._safe_projection()

        with (
            patch.object(order_class, "action_timbro_checkout_reserve", reserve_checkout),
            patch.object(order_class, "action_timbro_checkout_process", process_checkout),
        ):
            self.start_pos_tour("pos_timbro_checkout_qr_reload", pos_config=self.checkout_config)

        attempts = self.env["pos_timbro.checkout_attempt"].search(
            [
                ("order_id.config_id", "=", self.checkout_config.id),
            ]
        )
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempt_ids, [attempts.id, attempts.id])
        self.assertEqual(process_attempt_ids, [attempts.id, attempts.id])
        self.assertEqual(attempts.payment_id, "payment_pos_reload_tour")
        self.assertEqual(attempts.checkout_url, "https://checkout.timbro.example/pay/pos-reload-tour")

    def _paid_sale_in_an_open_session(self):
        config = self.timbro_config
        config.with_user(self.pos_user).open_ui()
        session = config.current_session_id
        session.set_opening_control(0, None)
        product = self.env["product.product"].search([("name", "=", "Timbro POS good")])
        taxes = self.timbro_tax.compute_all(100, session.currency_id, 1)
        result = self.env["pos.order"].sync_from_ui(
            [
                {
                    "amount_paid": taxes["total_included"],
                    "amount_return": 0,
                    "amount_tax": taxes["total_included"] - taxes["total_excluded"],
                    "amount_total": taxes["total_included"],
                    "date_order": fields.Datetime.to_string(fields.Datetime.now()),
                    "fiscal_position_id": config.default_fiscal_position_id.id,
                    "pricelist_id": config.pricelist_id.id,
                    "name": "Order timbro-refund-tour",
                    "lines": [
                        (
                            0,
                            0,
                            {
                                "price_unit": 100,
                                "product_id": product.id,
                                "price_subtotal": taxes["total_excluded"],
                                "price_subtotal_incl": taxes["total_included"],
                                "qty": 1,
                                "tax_ids": [(6, 0, self.timbro_tax.ids)],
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
                                "payment_method_id": config.payment_method_ids.filtered(
                                    lambda method: method.type == "cash"
                                ).id,
                            },
                        )
                    ],
                    "uuid": "timbro-refund-tour-0001",
                    "user_id": self.pos_user.id,
                    "to_invoice": True,
                    "timbro_document_code": "32",
                }
            ]
        )
        return self.env["pos.order"].browse(result["pos.order"][0]["id"])

    def test_refund_waits_until_the_sale_invoice_is_issued(self):
        sale = self._paid_sale_in_an_open_session()
        self.assertEqual(sale.timbro_fiscal_state, "fiscal_pending")
        self.start_pos_tour("pos_timbro_refund_waits_for_the_invoice", pos_config=self.timbro_config)
        self.assertFalse(
            self.env["pos.order"].search(
                [
                    ("config_id", "=", self.timbro_config.id),
                    ("is_refund", "=", True),
                    ("state", "!=", "draft"),
                ]
            )
        )

    def test_refund_of_an_issued_sale_syncs_without_a_document_type(self):
        sale = self._paid_sale_in_an_open_session()
        sale.account_move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_operation_id": "123e4567-e89b-12d3-a456-426614174111",
                "timbro_operation_status": "accepted",
                "timbro_fiscal_number": "E320000000111",
                "timbro_accepted_at": "2026-09-25T07:00:00Z",
                "timbro_signed_document_status": "ready",
                "timbro_signed_document_sha256": "b" * 64,
            }
        )
        self.assertEqual(sale.timbro_fiscal_state, "fiscal_issued")
        self.start_pos_tour("pos_timbro_refund_of_an_issued_sale", pos_config=self.timbro_config)
        refund = self.env["pos.order"].search(
            [
                ("config_id", "=", self.timbro_config.id),
                ("is_refund", "=", True),
            ]
        )
        self.assertEqual(len(refund), 1)
        self.assertIn(refund.state, ("paid", "done"))
        self.assertFalse(refund.timbro_document_code)
        self.assertEqual(refund.refunded_order_id, sale)
        self.assertEqual(refund.account_move.move_type, "out_refund")
        self.assertEqual(refund.account_move.l10n_latam_document_type_id.code, "34")


@tagged("post_install", "-at_install")
class PosTimbroPhoneTourTests(TimbroPosTourCommon):
    browser_size = "375x667"
    touch_enabled = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        checkout_method = cls.bank_payment_method.copy(
            default={
                "name": "Cobro con QR",
                "timbro_checkout_dedicated": True,
            }
        )
        cls.checkout_config = cls._create_timbro_config("Caja QR", "TQRP")
        cls.checkout_config.write(
            {
                "payment_method_ids": [(4, checkout_method.id)],
                "checkout_enabled": True,
                "checkout_merchant_account_id": "merchant_account_test",
                "checkout_payment_method_id": checkout_method.id,
                "checkout_allow_tips": False,
            }
        )

    def test_spanish_readiness_error_blocks_payment_on_a_phone(self):
        self.env["res.lang"]._activate_lang("es_ES")
        self.env["ir.module.module"].search([("state", "=", "installed")])._update_translations(
            filter_lang="es_ES",
        )
        self.pos_user.lang = "es_ES"
        self._set_numbering_readiness({"32": "action_required"})
        self.checkout_config.open_ui()
        self.checkout_config.current_session_id.set_opening_control(0, "Spanish readiness test")
        self.start_pos_tour("pos_timbro_sale_readiness_blocked_es_phone", pos_config=self.checkout_config)
        orders = self.env["pos.order"].search([("config_id", "=", self.checkout_config.id)])
        self.assertFalse(orders.mapped("payment_ids"))
        self.assertFalse(orders.mapped("account_move"))

    def test_phone_register_offers_the_invoice_type_and_the_qr_collection(self):
        collecting = {
            "attemptId": 1,
            "state": "collecting",
            "checkoutUrl": "https://checkout.timbro.example/pay/phone",
            "canCancel": True,
            "isLocked": True,
            "message": "Esperando el pago",
        }
        order_class = type(self.env["pos.order"])
        with (
            patch.object(
                order_class,
                "action_timbro_checkout_reserve",
                lambda self: {**collecting, "state": "reserved"},
            ),
            patch.object(order_class, "action_timbro_checkout_process", lambda self: collecting),
        ):
            self.start_pos_tour("pos_timbro_phone_controls", pos_config=self.checkout_config)


@tagged("post_install", "-at_install", "pos_timbro_b_composition", "-standard")
class PosTimbroBCompositionTourTests(PosTimbroTourTests):
    """Require an explicit selector in the native B + E composition lane."""

    def test_cashier_refund_keeps_e_route_after_config_moves_to_b(self):
        sale = self._paid_sale_in_an_open_session()
        sale.account_move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_operation_id": "123e4567-e89b-12d3-a456-426614174112",
                "timbro_operation_status": "accepted",
                "timbro_fiscal_number": "E320000000112",
                "timbro_accepted_at": "2026-09-25T07:00:00Z",
                "timbro_signed_document_sha256": "c" * 64,
            }
        )
        self.assertEqual(sale.timbro_fiscal_state, "fiscal_issued")
        session = sale.session_id
        closing_data = session.get_closing_control_data()
        cash_method = session.config_id._get_cash_payment_method()
        session.close_session_from_ui({cash_method.id: closing_data["default_cash_details"]["payment_amount"]})

        config = self.timbro_config
        config.write({"l10n_do_pos_fiscal_family": "b"})
        config.with_user(self.pos_user).open_ui()
        b_session = config.current_session_id
        b_session.set_opening_control(0, None)
        self.assertEqual(b_session.l10n_do_pos_fiscal_family, "b")

        self.start_pos_tour(
            "pos_timbro_refund_of_an_issued_sale_from_b_session",
            pos_config=config,
        )
        refund = self.env["pos.order"].search(
            [
                ("config_id", "=", config.id),
                ("is_refund", "=", True),
            ]
        )
        self.assertEqual(len(refund), 1)
        self.assertEqual(refund.refunded_order_id, sale)
        self.assertEqual(refund.session_id, b_session)
        self.assertEqual(refund.session_id.l10n_do_pos_fiscal_family, "b")
        self.assertEqual(refund.l10n_do_pos_fiscal_family, "e")
        self.assertFalse(refund.timbro_document_code)


@tagged("post_install", "-at_install")
class PosTimbroConfigurationTourTests(TimbroPosTourCommon):
    browser_size = "375x667"
    touch_enabled = True
    pending_order_uuid = "timbro-config-route-pending-order"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.family_config = cls._create_timbro_config("Fiscal family setup", "TFAM")
        if cls.family_config.company_id.account_fiscal_country_id.code != "DO":
            raise AssertionError("The POS fiscal-family form requires a Dominican fiscal company")
        cls.family_config.open_ui()
        session = cls.family_config.current_session_id
        session.set_opening_control(0, "Fiscal family setup test")
        cls.pending_order = cls.env["pos.order"].create(
            {
                "name": "Pending E-series POS sale",
                "session_id": session.id,
                "company_id": cls.family_config.company_id.id,
                "pricelist_id": cls.family_config.pricelist_id.id,
                "partner_id": cls.anonymous.id,
                "uuid": cls.pending_order_uuid,
                "amount_paid": 0,
                "amount_return": 0,
                "amount_tax": 0,
                "amount_total": 0,
            }
        )
        cls.pending_order.write({"state": "paid"})
        close_result = session.close_session_from_ui({})
        if close_result != {"status": True}:
            raise AssertionError(f"The test POS session did not close: {close_result}")
        cls.pending_order.invalidate_recordset()
        if cls.pending_order.state != "done" or cls.pending_order.l10n_do_pos_fiscal_family != "e":
            raise AssertionError("The test order must retain its E-series session origin")

    def _fiscal_family_form_url(self):
        return f"/odoo/m-pos.config/{self.family_config.id}"

    def _assert_pending_e_route_retained(self):
        self.family_config.invalidate_recordset()
        self.pending_order.invalidate_recordset()
        self.assertEqual(self.family_config.l10n_do_pos_fiscal_family, "e")
        self.assertEqual(self.pending_order.state, "done")
        self.assertEqual(self.pending_order.l10n_do_pos_fiscal_family, "e")
        self.assertTrue(self.pending_order._l10n_do_pos_fiscal_route_is_unresolved())

    def _start_tour_with_form_screenshot(self, tour_name):
        original_wait_ready = ChromeBrowser._wait_ready
        screenshot_captured = False

        def capture_rendered_form(browser, ready_code=None, timeout=60):
            nonlocal screenshot_captured
            ready = original_wait_ready(browser, ready_code, timeout)
            if ready and not screenshot_captured and "odoo.isTourReady" in ready_code:
                screenshot_captured = True
                if not original_wait_ready(browser, "Boolean(document.querySelector('.o_form_view'))", 10):
                    raise AssertionError("The POS configuration form was not rendered for its screenshot")
                browser._websocket_request(
                    "Runtime.evaluate",
                    params={
                        "expression": (
                            "document.querySelector(\".o_field_widget[name='l10n_do_pos_fiscal_family']\")"
                            ".scrollIntoView({block: 'center'})"
                        )
                    },
                )
                screenshot = browser.take_screenshot(prefix="sc_")
                if screenshot is None:
                    raise AssertionError("The rendered POS configuration screenshot could not be captured")
                screenshot.result(timeout=15)
            return ready

        with patch.object(ChromeBrowser, "_wait_ready", capture_rendered_form):
            self.start_tour(
                self._fiscal_family_form_url(),
                tour_name,
                login=self.pos_admin.login,
            )

    def test_pos_manager_cannot_change_a_pending_e_route_on_an_english_phone_form(self):
        self._start_tour_with_form_screenshot("pos_timbro_family_change_refusal_en_phone")
        self._assert_pending_e_route_retained()

    def test_pos_manager_sees_the_spanish_pending_route_refusal_on_a_phone_form(self):
        self.env["res.lang"]._activate_lang("es_ES")
        self.env["ir.module.module"].search([("state", "=", "installed")])._update_translations(
            filter_lang="es_ES",
        )
        self.pos_admin.lang = "es_ES"
        self.start_tour(
            self._fiscal_family_form_url(),
            "pos_timbro_family_change_refusal_es_phone",
            login=self.pos_admin.login,
        )
        self._assert_pending_e_route_retained()

"""Browser tours for the Timbro POS on Odoo 20."""

from unittest.mock import patch

from odoo import api
from odoo.addons.l10n_do_fiscal.tests.common import fake_taxpayer_directory, taxpayer_response
from odoo.addons.l10n_do_timbro.tests.common import fake_timbro
from odoo.exceptions import ValidationError
from odoo.tests import new_test_user, tagged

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
        # A typed RNC looks up the taxpayer directory; no tour reaches the real one.
        self.enterContext(fake_taxpayer_directory({}))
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

    def test_cashier_reloads_the_register_and_reprints_a_return(self):
        self.start_pos_tour("pos_timbro_credit_sale", pos_config=self.timbro_config)
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.start_pos_tour("pos_timbro_reload_and_reprint_return", pos_config=self.timbro_config)
        sale, refund = self.env["pos.order"].search([("config_id", "=", self.timbro_config.id)], order="id")
        self.assertEqual((sale.l10n_do_document_code, sale.is_refund), ("31", False))
        self.assertEqual((refund.refunded_order_id, refund.lines.refunded_orderline_id), (sale, sale.lines))
        self.assertEqual(refund.account_move.reversed_entry_id, sale.account_move)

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

    def test_cashier_adds_a_customer_from_the_taxpayer_directory(self):
        taxpayer = taxpayer_response(
            taxId="131246796", registeredName="FERRETERIA DIRECTORIO SRL", commercialName="FERRETERIA DIRECTORIO"
        )
        with fake_taxpayer_directory({"131246796": taxpayer}):
            self.start_pos_tour("pos_timbro_directory_customer", pos_config=self.timbro_config)
        customer = self.env["res.partner"].search([("vat", "=", "131246796")])
        self.assertRecordValues(
            customer,
            [
                {
                    "name": "FERRETERIA DIRECTORIO SRL",
                    "country_id": self.env.ref("base.do").id,
                    "l10n_do_fiscal_tax_regime": False,
                    "l10n_do_dgii_payment_regime": "NORMAL",
                    "l10n_do_dgii_status": "ACTIVO",
                }
            ],
        )
        order = self.env["pos.order"].search([("config_id", "=", self.timbro_config.id)])
        self.assertEqual((order.partner_id, order.l10n_do_document_code), (customer, "31"))

    def _directory_ferreteria(self):
        return {
            "131246796": taxpayer_response(
                taxId="131246796", registeredName="FERRETERIA DIRECTORIO SRL", commercialName="FERRETERIA DIRECTORIO"
            )
        }

    def test_a_cashier_who_cannot_create_customers_sees_no_directory(self):
        cashier = new_test_user(
            self.env,
            "pos_cashier_no_contacts",
            groups="base.group_user,point_of_sale.group_pos_user",
            company_id=self.timbro_config.company_id.id,
        )
        self.assertFalse(self.env["res.partner"].with_user(cashier).has_access("create"))
        with fake_taxpayer_directory(self._directory_ferreteria()) as requests_made:
            self.start_pos_tour(
                "pos_timbro_directory_without_create_right", pos_config=self.timbro_config, login=cashier.login
            )
        self.assertEqual(requests_made, [])

    def test_a_customer_the_directory_cannot_create_opens_its_details(self):
        partner_class = self.registry["res.partner"]
        create = partner_class.create

        @api.model_create_multi
        def refuse_directory_customers(model, vals_list):
            if any("l10n_do_dgii_checked_on" in vals for vals in vals_list):
                raise ValidationError(model.env._("The test refuses customers from the directory."))
            return create(model, vals_list)

        with (
            fake_taxpayer_directory(self._directory_ferreteria()),
            patch.object(partner_class, "create", refuse_directory_customers),
        ):
            self.start_pos_tour("pos_timbro_directory_create_fails", pos_config=self.timbro_config)
        self.assertFalse(self.env["res.partner"].search([("vat", "=", "131246796")]))

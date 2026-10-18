"""Browser tours for the Timbro POS on Odoo 20."""

from unittest.mock import patch

from odoo.addons.l10n_do_fiscal.tests.common import fake_taxpayer_directory
from odoo.addons.l10n_do_timbro.tests.common import fake_timbro
from odoo.tests import tagged

from .common import TimbroPosTourCommon, fake_checkout, fiscal_header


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
        # The register reprints from this once the DGII accepts: the ticket then carries the e-CF itself.
        self.assertEqual(
            order.timbro_receipt_identity,
            {
                "document": "Factura de Consumo Electrónica",
                "number": "E320000000001",
                "expires_on": None,
                "issuer_tax_id": "131793916",
                "issuer_name": "Colmado Timbro",
                "issuer_trade_name": "Colmado El Conde",
                "issuer_address": "Calle El Conde 101, Zona Colonial",
                "issued_on": "01-10-2026",
                "buyer_tax_id": None,
                "buyer_name": None,
                "modified_number": None,
                "modification_code": None,
                "modification": False,
                "url": "https://ecf.dgii.gov.do/testecf/ConsultaTimbre?ENCF=E320000000001",
                "security_code": "Ab3+9z",
                "signed_at": "01-10-2026 08:00:00",
                "exempt_lines": [],
            },
        )
        # The DGII's field names print in Spanish for a cashier working in English (Informe Técnico e-CF, 18.2).
        receipt = order.with_context(lang="en_US").order_receipt_generate_html()
        self.assertEqual(
            fiscal_header(receipt),
            [
                "Colmado El Conde",
                "Colmado Timbro",
                "RNC: 131793916",
                "Dirección: Calle El Conde 101, Zona Colonial",
                "Factura de Consumo Electrónica",
                "e-NCF: E320000000001",
                "Fecha de Emisión: 01-10-2026",
            ],
        )
        self.assertRegex(receipt, r"Código de Seguridad: <span[^>]*>Ab3\+9z<")
        self.assertRegex(receipt, r"Fecha de Firma Digital: <span[^>]*>01-10-2026 08:00:00<")
        self.assertRegex(receipt, r'class="timbro-signature[^"]*">\s*<img [^>]*src="data:image')
        self.assertNotIn("not valid as an invoice", receipt)
        return order

    def test_cashier_cash_sale_is_invoiced_as_e32_to_the_final_consumer(self):
        self.start_pos_tour("pos_timbro_cash_sale", pos_config=self.timbro_config)
        self._issued_sale()

    def test_cashier_prints_a_credit_invoice_that_names_its_buyer_and_marks_its_exempt_line(self):
        exempt = self.timbro_tax.copy(
            {"name": "POS Timbro exempt", "amount": 0, "l10n_do_tax_classification": "exempt"}
        )
        self.env["product.product"].create(
            {
                "name": "Timbro POS exempt",
                "available_in_pos": True,
                "list_price": 50,
                "company_id": self.timbro_config.company_id.id,
                "taxes_id": [(6, 0, exempt.ids)],
            }
        )
        PosOrder = type(self.env["pos.order"])
        read = PosOrder.read

        def read_after_timbro_accepts(records, fields=None, *args, **kwargs):
            # Timbro accepts the sale while the register waits to print it.
            if fields and "timbro_receipt_identity" in fields:
                records.env["l10n_do_timbro.outbox"]._cron_drain()
            return read(records, fields, *args, **kwargs)

        # The drain writes, so the register's read runs on a read/write cursor.
        read_after_timbro_accepts._readonly = False
        self.enterContext(patch.object(PosOrder, "read", read_after_timbro_accepts))
        self.start_pos_tour("pos_timbro_credit_invoice_ticket", pos_config=self.timbro_config)

        order = self.env["pos.order"].search([("config_id", "=", self.timbro_config.id)])
        self.assertEqual(order.partner_id, self.rnc_customer)
        self.assertEqual(
            [(request["type"], request["expectedTotals"]["total"]) for request in self.timbro.created],
            [("E31", "168.00")],
        )
        self.assertEqual(order.timbro_fiscal_state, "fiscal_issued")

    def test_cashier_sells_while_timbro_reviews_the_setup(self):
        # The sale is recorded and its invoice waits in the outbox until Timbro can issue it.
        self.timbro_config.company_id._timbro_integration().invoices_status = "pending"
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

from unittest.mock import patch

from odoo import Command
from odoo.addons.timbro.tests.common import API_KEY, connect_timbro, fake_timbro, timbro_company
from odoo.tests.common import TransactionCase, tagged

from .common import fake_checkout


@tagged("post_install", "-at_install")
class TimbroCheckoutPaymentTests(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env, self.company = timbro_company(self.env, country_code=False)
        self.env["account.chart.template"].try_loading("generic_coa", self.company, install_demo=False)
        # The generic chart sets the United States and its dollar; Timbro Checkout charges in pesos.
        self.company.currency_id = self.env.ref("base.DOP")
        self.journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "sale")], limit=1
        )
        tax_group = self.env["account.tax.group"].create({"name": "ITBIS", "company_id": self.company.id})
        self.tax = self.env["account.tax"].create(
            {
                "name": "ITBIS 18%",
                "amount": 18,
                "type_tax_use": "sale",
                "company_id": self.company.id,
                "tax_group_id": tax_group.id,
            }
        )
        self.customer = self.env["res.partner"].create({"name": "Cliente de contado"})
        self.enterContext(fake_timbro())
        self.checkout = self.enterContext(fake_checkout())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        connect_timbro(self.company)
        self.provider = self.env.ref("payment_timbro.payment_provider_timbro").copy(
            {"company_id": self.company.id, "is_published": True}
        )
        self.provider.journal_id = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "bank")], limit=1
        )

    def test_the_provider_can_be_published_from_its_form(self):
        # Odoo shows the Published button only for a provider that names its installed module.
        self.assertEqual(self.env.ref("payment_timbro.payment_provider_timbro").module_state, "installed")

    def _process(self):
        self.env["payment.data"]._cron_process()
        self.env.invalidate_all()

    def _posted_invoice(self):
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": self.customer.id,
                "invoice_line_ids": [Command.create({"name": "Café", "price_unit": 100, "tax_ids": self.tax.ids})],
            }
        )
        invoice.action_post()
        return invoice

    def _transaction(self, invoice, reference):
        return self.env["payment.transaction"].create(
            {
                "provider_id": self.provider.id,
                "payment_method_id": self.provider.payment_method_ids[:1].id,
                "reference": reference,
                "amount": invoice.amount_total,
                "currency_id": invoice.currency_id.id,
                "partner_id": invoice.partner_id.id,
                "operation": "online_redirect",
                "invoice_ids": [Command.set(invoice.ids)],
            }
        )

    def test_an_invoice_paid_on_checkout_is_reconciled_and_refunds_wait_for_timbro_review(self):
        invoice = self._posted_invoice()
        tx = self._transaction(invoice, "INV-TIMBRO-1")

        processing_values = tx._get_processing_values()

        [request] = self.checkout.payments.values()
        self.assertEqual(request["amount"], {"currency": "DOP", "value": "118.00"})
        self.assertEqual(request["tax"], {"includedAmount": "18.00"})
        self.assertIn("/payment/timbro/return?reference=INV-TIMBRO-1", request["returnUrl"])
        self.assertIn("checkout", processing_values["redirect_form_html"])

        self.checkout.payment_status = "succeeded"
        tx._timbro_refresh()
        self._process()
        self.assertEqual(tx.state, "done")
        self.assertIn(invoice.payment_state, {"in_payment", "paid"})

        tx.action_refund(amount_to_refund=50)
        refund = tx.child_transaction_ids
        self._process()
        [refund_request] = self.checkout.refunds.values()
        self.assertEqual(refund_request["amount"], {"currency": "DOP", "value": "50.00"})
        self.assertEqual(refund.state, "pending")
        self.assertIn("Timbro will review this refund", refund.state_message)

        self.checkout.refund_status = "succeeded"
        self.company._timbro_handle_webhook_event(
            {"type": "refund.succeeded", "data": {"id": refund.provider_reference}}
        )
        self._process()
        self.assertEqual(refund.state, "done")

    def test_a_payment_without_invoices_leaves_the_tax_to_checkout(self):
        tx = self.env["payment.transaction"].create(
            {
                "provider_id": self.provider.id,
                "payment_method_id": self.provider.payment_method_ids[:1].id,
                "reference": "ORDER-TIMBRO-1",
                "amount": 250.0,
                "currency_id": self.env.ref("base.DOP").id,
                "partner_id": self.customer.id,
                "operation": "online_redirect",
            }
        )

        tx._get_processing_values()

        [request] = self.checkout.payments.values()
        self.assertEqual(request["amount"], {"currency": "DOP", "value": "250.00"})
        self.assertEqual(request["description"], "ORDER-TIMBRO-1")
        self.assertNotIn("tax", request)
        self.assertNotIn("invoicing", request)

    def test_the_provider_follows_the_mode_of_the_connected_key(self):
        self.company.write(
            {"country_id": self.env.ref("base.do").id, "account_fiscal_country_id": self.env.ref("base.do").id}
        )

        self.company._timbro_connect("sk_live_odoo_native")
        self.assertTrue(self.provider.is_live)

        self.company._timbro_connect(API_KEY)
        self.assertFalse(self.provider.is_live)

    def test_a_payment_says_why_it_cannot_start_while_the_company_is_not_connected(self):
        self.company._timbro_disconnect()
        invoice = self._posted_invoice()
        tx = self._transaction(invoice, "INV-TIMBRO-NC")

        tx._get_processing_values()

        self.assertEqual(tx.state, "error")
        self.assertIn("Connect Odoo to Timbro", tx.state_message)
        self.assertEqual(self.checkout.payments, {})

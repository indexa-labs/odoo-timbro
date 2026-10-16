from unittest.mock import patch

from odoo import Command
from odoo.addons.l10n_do_timbro.tests.common import connect_signed_in, dominican_company, fake_timbro
from odoo.addons.payment_timbro.tests.common import fake_checkout
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TimbroECFPaymentTests(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env, self.company, self.journal, self.tax = dominican_company(self.env)
        self.enterContext(fake_timbro())
        self.checkout = self.enterContext(fake_checkout())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        connect_signed_in(self.company)
        self.provider = self.env.ref("payment_timbro.payment_provider_timbro").copy(
            {"company_id": self.company.id, "is_published": True}
        )
        self.provider.journal_id = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "bank")], limit=1
        )

    def _process(self):
        self.env["payment.data"]._cron_process()
        self.env.invalidate_all()

    def _drain(self):
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

    def _posted_invoice(self):
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": self.company.l10n_do_final_consumer_partner_id.id,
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

    def test_a_payment_collects_the_accepted_e_cf_and_its_refund_carries_the_e34(self):
        invoice = self._posted_invoice()
        self._drain()
        self.checkout.invoice_totals[invoice.timbro_invoice_id] = {"currency": "DOP", "value": "118.00"}
        abandoned = self._transaction(invoice, "INV-TIMBRO-2")
        abandoned._get_processing_values()
        tx = self._transaction(invoice, "INV-TIMBRO-3")

        tx._get_processing_values()

        request = self.checkout.payments[tx.provider_reference]
        self.assertEqual(request["invoicing"], {"mode": "existing", "invoiceId": invoice.timbro_invoice_id})
        self.assertNotIn("items", request)
        self.assertEqual(self.checkout.canceled, {abandoned.provider_reference})
        self.checkout.payment_status = "succeeded"
        tx._timbro_refresh()
        self._process()
        self.assertEqual(abandoned.state, "cancel")
        self.assertEqual(tx.state, "done")

        tx.action_refund(amount_to_refund=118)
        refund = tx.child_transaction_ids
        reversal = (
            self.env["account.move.reversal"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"journal_id": invoice.journal_id.id, "reason": "Devolución"})
        )
        note = self.env["account.move"].browse(reversal.refund_moves()["res_id"])
        note.action_post()
        self._drain()

        self.assertEqual(note.timbro_invoice_status, "accepted")
        self.assertEqual(refund.invoice_ids, note)
        self.assertEqual(self.checkout.refund_invoices, {refund.provider_reference: note.timbro_invoice_id})
        self.checkout.refund_status = "succeeded"
        refund._timbro_refresh()
        self._process()
        self.assertEqual(refund.state, "done")
        self.assertIn(note.payment_state, {"in_payment", "paid"})

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging

from odoo import models
from odoo.addons.l10n_do_timbro.models.projection import ACCEPTED_INVOICE_STATUSES
from odoo.exceptions import UserError
from timbro_sdk import TimbroError

_logger = logging.getLogger(__name__)


class PaymentTransaction(models.Model):
    _inherit = "payment.transaction"

    def _timbro_collected_invoice(self):
        """The invoice this payment collects in full, when its e-CF is accepted and Checkout can take it by id."""
        invoice = self.invoice_ids
        if (
            len(invoice) == 1
            and invoice.currency_id.name == "DOP"
            and invoice.timbro_invoice_status in ACCEPTED_INVOICE_STATUSES
            and not invoice.currency_id.compare_amounts(self.amount, invoice.amount_total)
        ):
            return invoice
        return invoice.browse()

    def _timbro_collection_terms(self):
        invoice = self._timbro_collected_invoice()
        if invoice:
            # Checkout takes the sale from the e-CF, and its refunds can then carry the E34.
            return {
                "sale": {"kind": "invoice", "invoiceId": invoice.timbro_invoice_id},
                "invoicing": {"mode": "existing", "invoiceId": invoice.timbro_invoice_id},
            }
        return super()._timbro_collection_terms()

    def _timbro_refund_tax(self, *, client=None):
        """Use the exact credit-note ITBIS on partial refunds when a posted credit note matches this refund."""
        source = self.source_transaction_id
        if source and source.amount and self.currency_id.compare_amounts(-self.amount, source.amount) < 0:
            note = self.invoice_ids or self._timbro_credit_note()
            if len(note) == 1:
                return note.amount_tax
        return super()._timbro_refund_tax(client=client)

    def _timbro_prepare_collection(self, client):
        result = super()._timbro_prepare_collection(client)
        invoice = self._timbro_collected_invoice()
        if invoice:
            self._timbro_cancel_superseded(client, invoice)
        return result

    def _timbro_cancel_superseded(self, client, invoice):
        """Cancel the invoice's earlier open Checkout payments: Checkout collects an invoice through one at a time."""
        earlier = self.search(
            [
                ("id", "!=", self.id),
                ("provider_code", "=", "timbro"),
                ("operation", "!=", "refund"),
                ("state", "in", ("draft", "pending")),
                ("provider_reference", "!=", False),
                ("invoice_ids", "in", invoice.ids),
            ]
        )
        for tx in earlier:
            try:
                tx._record(client.payments.cancel(tx.provider_reference))
            except TimbroError as error:
                _logger.warning("Timbro Checkout payment of transaction %s not canceled: %s", tx.reference, error)

    def _timbro_credit_note(self):
        """The posted credit note this refund pays back: it reverses the collected invoice for the same amount."""
        invoice = self.source_transaction_id._timbro_collected_invoice()
        if not invoice:
            return self.env["account.move"]
        taken = (self.source_transaction_id.child_transaction_ids - self).invoice_ids
        return (
            self.env["account.move"]
            .search(
                [
                    ("move_type", "=", "out_refund"),
                    ("state", "=", "posted"),
                    ("reversed_entry_id", "=", invoice.id),
                    ("id", "not in", taken.ids),
                ]
            )
            .filtered(lambda note: not note.currency_id.compare_amounts(note.amount_total, -self.amount))[:1]
        )

    def _timbro_attach_credit_note(self):
        """Link each refund to its credit note and attach the accepted E34 to the Checkout refund."""
        for tx in self.filtered(lambda tx: tx.provider_code == "timbro" and tx.operation == "refund"):
            note = tx.invoice_ids or tx._timbro_credit_note()
            if not note:
                continue
            if not tx.invoice_ids:
                # Odoo then reconciles the refund's payment with the credit note.
                tx.with_context(payment_safe_write=True).invoice_ids = note
            if not tx.provider_reference or note.timbro_invoice_status not in ACCEPTED_INVOICE_STATUSES:
                continue
            try:
                with tx.company_id._timbro_checkout_client() as client:
                    client.refunds.attach_invoice(tx.provider_reference, {"invoiceId": note.timbro_invoice_id})
            except (TimbroError, UserError) as error:
                _logger.warning("E34 of %s not attached to Checkout refund %s: %s", note.name, tx.reference, error)

    def _send_refund_request(self):
        result = super()._send_refund_request()
        if self.provider_code == "timbro":
            self._timbro_attach_credit_note()
        return result

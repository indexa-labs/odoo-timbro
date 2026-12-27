# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging

from odoo import models
from odoo.addons.l10n_do_timbro.models.projection import ACCEPTED_INVOICE_STATUSES
from odoo.exceptions import UserError, ValidationError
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

    def _timbro_matching_credit_note(self):
        """Match a posted credit note on this refund or one reversing the collected e-CF invoice."""
        if self.invoice_ids:
            note = super()._timbro_matching_credit_note()
            invoice = self.source_transaction_id._timbro_collected_invoice()
            if note and invoice and note.reversed_entry_id != invoice:
                raise ValidationError(
                    self.env._(
                        "The credit note linked to this refund does not reverse the invoice collected by "
                        "the original Timbro Checkout payment."
                    )
                )
            return note
        return self._timbro_credit_note(raise_on_ambiguous=True)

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

    def _timbro_credit_note(self, *, raise_on_ambiguous=False):
        """The posted credit note this refund pays back: it reverses the collected invoice for the same amount."""
        invoice = self.source_transaction_id._timbro_collected_invoice()
        if not invoice:
            return self.env["account.move"]
        taken = (self.source_transaction_id.child_transaction_ids - self).invoice_ids
        notes = (
            self.env["account.move"]
            .search(
                [
                    ("move_type", "=", "out_refund"),
                    ("state", "=", "posted"),
                    ("reversed_entry_id", "=", invoice.id),
                    ("id", "not in", taken.ids),
                ]
            )
            .filtered(
                lambda note: (
                    note.currency_id == self.currency_id
                    and not note.currency_id.compare_amounts(note.amount_total, -self.amount)
                )
            )
        )
        if len(notes) > 1:
            if raise_on_ambiguous:
                raise ValidationError(
                    self.env._(
                        "Multiple posted credit notes match this partial refund. Link the exact credit note "
                        "to this refund transaction so Timbro can determine its exact ITBIS."
                    )
                )
            return self.env["account.move"]
        return notes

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

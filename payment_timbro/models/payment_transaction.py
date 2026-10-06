# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging
from urllib.parse import urlencode

from odoo import models
from odoo.addons.l10n_do_timbro.models.client import error_text
from odoo.addons.payment import utils as payment_utils
from odoo.exceptions import UserError, ValidationError
from odoo.tools.urls import urljoin
from timbro_payments import TimbroError

from ..controllers.main import RETURN_ROUTE

_logger = logging.getLogger(__name__)


class PaymentTransaction(models.Model):
    _inherit = "payment.transaction"

    def _get_specific_rendering_values(self, processing_values):
        """Create the Checkout payment and send the payer to its hosted page."""
        if self.provider_code != "timbro":
            return super()._get_specific_rendering_values(processing_values)
        return_url = urljoin(
            self.provider_id.get_base_url(), f"{RETURN_ROUTE}?{urlencode({'reference': self.reference})}"
        )
        request = {
            "paymentReference": self.reference,
            "returnUrl": return_url,
            # The payer pays exactly what Odoo records: no tips and no split between payers.
            "checkoutPreferences": {"splits": False, "tips": False},
        }
        invoice = self._timbro_collected_invoice()
        if invoice:
            # Checkout takes the sale from the e-CF, and its refunds can then carry the E34.
            request["invoicing"] = {"mode": "existing", "invoiceId": invoice.timbro_invoice_id}
        else:
            request.update({"amount": self._timbro_money(self.amount), "description": self.reference})
            if self.invoice_ids:
                # Without invoices, Checkout applies the business's tax policy.
                request["tax"] = {"includedAmount": self._timbro_money(self._timbro_included_tax())["value"]}
        try:
            with self.company_id._timbro_payments_client() as client:
                if invoice:
                    self._timbro_cancel_superseded(client, invoice)
                payment = client.payments.create(request)
        except TimbroError as error:
            self._set_error(error_text(error, self.env))
            return {}
        except UserError as error:
            self._set_error(str(error))
            return {}
        self.provider_reference = payment["id"]
        url = payment["checkout"]["url"]
        return {"api_url": url, "http_method": "get", "url_params": payment_utils.extract_url_params(url)}

    def _timbro_collected_invoice(self):
        """The invoice this payment collects in full, when its e-CF is accepted and Checkout can take it by id."""
        invoice = self.invoice_ids
        if (
            len(invoice) == 1
            and invoice.currency_id.name == "DOP"
            and invoice.timbro_invoice_status in {"accepted", "accepted_with_findings"}
            and not invoice.currency_id.compare_amounts(self.amount, invoice.amount_total)
        ):
            return invoice
        return invoice.browse()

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
            if not tx.provider_reference or note.timbro_invoice_status not in {"accepted", "accepted_with_findings"}:
                continue
            try:
                with tx.company_id._timbro_payments_client() as client:
                    client.refunds.attach_invoice(tx.provider_reference, {"invoiceId": note.timbro_invoice_id})
            except (TimbroError, UserError) as error:
                _logger.warning("E34 of %s not attached to Checkout refund %s: %s", note.name, tx.reference, error)

    def _timbro_money(self, amount):
        currency = self.currency_id
        return {"currency": currency.name, "value": f"{currency.round(amount):.{currency.decimal_places}f}"}

    def _timbro_included_tax(self):
        """The ITBIS inside this payment: its share of the paid invoices' tax."""
        total = sum(self.invoice_ids.mapped("amount_total"))
        return sum(self.invoice_ids.mapped("amount_tax")) * self.amount / total if total else 0.0

    def _send_refund_request(self):
        if self.provider_code != "timbro":
            return super()._send_refund_request()
        request = {
            "paymentId": self.source_transaction_id.provider_reference,
            "refundReference": self.reference,
            "amount": self._timbro_money(-self.amount),
        }
        try:
            with self.company_id._timbro_payments_client() as client:
                refund = client.refunds.create(request)
        except TimbroError as error:
            raise ValidationError(error_text(error, self.env)) from error
        except UserError as error:
            raise ValidationError(str(error)) from error
        self.with_context(payment_safe_write=True).provider_reference = refund["id"]
        self._timbro_attach_credit_note()
        self._record(refund)
        return None

    def _timbro_refresh(self):
        """Read each transaction's payment or refund from Checkout and queue it for processing."""
        for tx in self.filtered(lambda tx: tx.provider_code == "timbro" and tx.provider_reference):
            try:
                with tx.company_id._timbro_payments_client() as client:
                    resources = client.refunds if tx.operation == "refund" else client.payments
                    data = resources.retrieve(tx.provider_reference)
            except (TimbroError, UserError) as error:
                _logger.warning("Timbro Checkout status of transaction %s not read: %s", tx.reference, error)
                continue
            tx._record(data)

    def _apply_updates(self, payment_data):
        if self.provider_code != "timbro":
            return super()._apply_updates(payment_data)
        self.provider_reference = payment_data["id"]
        status = payment_data.get("status")
        if self.operation == "refund":
            if status == "succeeded":
                self._set_done()
            elif status == "declined":
                self._set_error(
                    (payment_data.get("decline") or {}).get("message") or self.env._("Checkout declined the refund.")
                )
            elif status == "operator_required":
                self._set_pending(
                    state_message=self.env._(
                        "Timbro will review this refund. The money returns to the customer once it is approved."
                    )
                )
            else:
                self._set_pending()
        elif status == "succeeded":
            self._set_done()
        elif status in {"canceled", "expired"}:
            self._set_canceled()
        else:
            # A declined card leaves the payment open: the payer may try again until it expires.
            self._set_pending(state_message=(payment_data.get("lastDecline") or {}).get("message"))
        return None

    def _extract_amount_data(self, payment_data):
        if self.provider_code != "timbro":
            return super()._extract_amount_data(payment_data)
        amount = payment_data["amount"]
        return {"amount": float(amount["value"]), "currency_code": amount["currency"]}

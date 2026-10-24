# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging
from urllib.parse import urlencode

from odoo import models
from odoo.addons.payment import utils as payment_utils
from odoo.addons.timbro.models.client import error_text
from odoo.exceptions import UserError, ValidationError
from odoo.tools.urls import urljoin
from timbro_payments import TimbroError

from ..controllers.main import RETURN_ROUTE
from ..utils import timbro_amount, timbro_money

_logger = logging.getLogger(__name__)


class PaymentTransaction(models.Model):
    _inherit = "payment.transaction"

    def _get_specific_rendering_values(self, processing_values):
        """Create the Checkout payment and send the payer to its hosted page."""
        if self.provider_code != "timbro":
            return super()._get_specific_rendering_values(processing_values)
        request = self._timbro_payment_request()
        try:
            with self.company_id._timbro_payments_client() as client:
                payment = self._timbro_create_payment(client, request)
        except (TimbroError, UserError) as error:
            # Opening the client can fail before the payment is created, for example without a connection.
            if self.state != "error":
                message = error_text(error, self.env) if isinstance(error, TimbroError) else str(error)
                self.with_context(payment_safe_write=True)._set_error(message)
            return {}
        url = payment["checkout"]["url"]
        return {"api_url": url, "http_method": "get", "url_params": payment_utils.extract_url_params(url)}

    def _timbro_payment_request(self, return_url=None):
        """The Checkout payment request for this transaction.

        The payer comes back to `return_url`, or to Odoo's payment status page when it is None.
        """
        return {
            "paymentReference": self.reference,
            "returnUrl": return_url
            or urljoin(self.provider_id.get_base_url(), f"{RETURN_ROUTE}?{urlencode({'reference': self.reference})}"),
            # The payer pays exactly what Odoo records: no tips and no split between payers.
            "checkoutPreferences": {"splits": False, "tips": False},
            **self._timbro_collection_terms(),
        }

    def _timbro_create_payment(self, client, request):
        """Create this transaction's Checkout payment from `request` and return it.

        A failure is stored on the transaction and raised again.
        """
        tx = self.with_context(payment_safe_write=True)
        try:
            self._timbro_prepare_collection(client)
            payment = client.payments.create(request)
        except TimbroError as error:
            tx._set_error(error_text(error, self.env))
            raise
        except UserError as error:
            tx._set_error(str(error))
            raise
        tx.provider_reference = payment["id"]
        return payment

    def _timbro_collection_terms(self):
        """What Checkout collects: the amount of this transaction and the ITBIS inside it."""
        terms = {"amount": self._timbro_money(self.amount), "description": self.reference}
        # Without invoices, Checkout applies the business's tax policy.
        if self.invoice_ids:
            terms["tax"] = {"includedAmount": timbro_amount(self.currency_id, self._timbro_included_tax())}
        return terms

    def _timbro_prepare_collection(self, client):
        """Hook to settle earlier Checkout payments before this one is created."""

    def _timbro_money(self, amount):
        return timbro_money(self.currency_id, amount)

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
        self._record(refund)
        return None

    def _timbro_refresh(self):
        """Read each transaction's payment or refund from Checkout and queue it for processing.

        Return the transactions whose status was read.
        """
        read = self.browse()
        for tx in self.filtered(lambda tx: tx.provider_code == "timbro" and tx.provider_reference):
            try:
                with tx.company_id._timbro_payments_client() as client:
                    resources = client.refunds if tx.operation == "refund" else client.payments
                    data = resources.retrieve(tx.provider_reference)
            except (TimbroError, UserError) as error:
                _logger.warning("Timbro Checkout status of transaction %s not read: %s", tx.reference, error)
                continue
            tx._record(data)
            read |= tx
        return read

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

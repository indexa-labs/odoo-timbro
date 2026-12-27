# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging
from urllib.parse import urlencode

from odoo import models
from odoo.addons.payment import utils as payment_utils
from odoo.addons.timbro.models.client import error_text
from odoo.exceptions import UserError, ValidationError
from odoo.tools.urls import urljoin
from timbro_sdk import TimbroError

from ..controllers.main import RETURN_ROUTE
from ..utils import (
    timbro_amount,
    timbro_decimal,
    timbro_money,
    timbro_move_itbis,
    timbro_zero_refund_tax,
)

_logger = logging.getLogger(__name__)


class PaymentTransaction(models.Model):
    _inherit = "payment.transaction"

    def _get_specific_rendering_values(self, processing_values):
        """Create the Checkout payment and send the payer to its hosted page."""
        if self.provider_code != "timbro":
            return super()._get_specific_rendering_values(processing_values)
        request = self._timbro_payment_request()
        try:
            with self.company_id._timbro_checkout_client() as client:
                payment = self._timbro_create_payment(client, request)
        except (TimbroError, UserError) as error:
            # Opening the client can fail before the payment is created, for example without a connection.
            if self.state != "error":
                message = error_text(error, self.env) if isinstance(error, TimbroError) else str(error)
                self.with_context(payment_safe_write=True)._set_error(message)
            return {}
        url = (payment.get("nextAction") or {}).get("url")
        if not url:
            self.with_context(payment_safe_write=True)._set_error(
                self.env._("Timbro did not return a checkout link for this payment.")
            )
            return {}
        return {"api_url": url, "http_method": "get", "url_params": payment_utils.extract_url_params(url)}

    def _timbro_payment_request(self, return_url=None):
        """The Checkout payment request for this transaction.

        The payer comes back to `return_url`, or to Odoo's payment status page when it is None.
        """
        return {
            "reference": self.reference,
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
        sale = {"kind": "amount", "amount": self._timbro_money(self.amount), "description": self.reference}
        included_tax = self._timbro_included_tax()
        # Without invoices or an order, Checkout applies the business's tax policy.
        if included_tax is not None:
            sale["tax"] = {"includedAmount": timbro_amount(self.currency_id, included_tax)}
        return {"sale": sale}

    def _timbro_prepare_collection(self, client):
        """Hook to settle earlier Checkout payments before this one is created."""

    def _timbro_money(self, amount):
        return timbro_money(self.currency_id, amount)

    def _timbro_included_tax(self):
        """The ITBIS inside this payment from local records, or None when Checkout applies the tax policy."""
        if not self.invoice_ids:
            return None
        total = sum(self.invoice_ids.mapped("amount_total"))
        return sum(self.invoice_ids.mapped("amount_tax")) * self.amount / total if total else 0.0

    def _timbro_matching_credit_note(self):
        """Return the single posted credit note matching this refund's amount and currency, if any."""
        notes = self.invoice_ids.filtered(
            lambda move: (
                move.move_type == "out_refund"
                and move.state == "posted"
                and move.currency_id == self.currency_id
                and not self.currency_id.compare_amounts(move.amount_total, -self.amount)
            )
        )
        if len(notes) > 1:
            raise ValidationError(
                self.env._(
                    "Multiple posted credit notes match this partial refund. Link the exact credit note "
                    "to this refund transaction so Timbro can determine its exact ITBIS."
                )
            )
        if notes:
            source = self.source_transaction_id
            if notes.reversed_entry_id and source.invoice_ids and notes.reversed_entry_id not in source.invoice_ids:
                raise ValidationError(
                    self.env._(
                        "The credit note linked to this refund does not reverse the invoice collected by "
                        "the original Timbro Checkout payment."
                    )
                )
            return notes
        return self.env["account.move"]

    def _timbro_credit_note_itbis(self, note):
        """Return exact ITBIS from `note`'s classified tax lines, or raise ValidationError."""
        itbis = timbro_move_itbis(note, self.currency_id)
        if itbis is None:
            raise ValidationError(
                self.env._(
                    "Timbro needs the exact ITBIS for this partial refund. Classify every tax on the "
                    "matching credit note so its exact ITBIS can be determined."
                )
            )
        return itbis

    def _timbro_source_included_tax(self, *, client=None):
        """The exact ITBIS collected on this payment as a Decimal, or None when it cannot be proven."""
        currency = self.currency_id
        zero = timbro_decimal(currency, 0)
        if self.invoice_ids:
            move_taxes = [timbro_move_itbis(inv, currency) for inv in self.invoice_ids]
            if all(tax is not None for tax in move_taxes):
                total = sum(
                    (timbro_decimal(currency, amount) for amount in self.invoice_ids.mapped("amount_total")), zero
                )
                tax = sum(move_taxes, zero)
                if tax == zero:
                    return zero
                if total and timbro_decimal(currency, self.amount) == total:
                    return tax
        else:
            source_tax = self._timbro_included_tax()
            if source_tax is not None:
                return timbro_decimal(currency, source_tax)
        if client is not None and self.provider_reference:
            payment = client.payments.retrieve(self.provider_reference)
            included = (payment.get("tax") or {}).get("includedAmount")
            if included is not None:
                return timbro_decimal(currency, included)
        return None

    def _timbro_refund_tax(self, *, client=None):
        """The exact ITBIS returned by this refund as a Decimal, or None for full refunds.

        Raises `ValidationError` when a partial refund cannot prove its exact ITBIS.
        """
        source = self.source_transaction_id
        currency = self.currency_id
        if not source or not source.amount or currency.compare_amounts(source.amount, 0) <= 0:
            return None
        refund_amount = timbro_decimal(currency, -self.amount)
        source_amount = timbro_decimal(currency, source.amount)
        if refund_amount >= source_amount:
            return None
        note = self._timbro_matching_credit_note()
        if note:
            return self._timbro_credit_note_itbis(note)
        source_tax = source._timbro_source_included_tax(client=client)
        zero_tax = timbro_zero_refund_tax(client, currency, source.provider_reference, source_tax=source_tax)
        if zero_tax is not None:
            return zero_tax
        raise ValidationError(
            self.env._(
                "Timbro needs the exact ITBIS for this partial refund. Post a matching credit note "
                "with classified ITBIS taxes before refunding."
            )
        )

    def _timbro_refund_request(self, *, client=None):
        """The Checkout refund request for this transaction, including exact `taxAmount` on partial refunds."""
        request = {
            "paymentId": self.source_transaction_id.provider_reference,
            "refundReference": self.reference,
            "amount": self._timbro_money(-self.amount),
        }
        tax = self._timbro_refund_tax(client=client)
        if tax is not None:
            request["taxAmount"] = self._timbro_money(tax)
        return request

    def _send_refund_request(self):
        if self.provider_code != "timbro":
            return super()._send_refund_request()
        try:
            with self.company_id._timbro_checkout_client() as client:
                request = self._timbro_refund_request(client=client)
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
                with tx.company_id._timbro_checkout_client() as client:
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
        elif status == "authorized":
            # Manual-capture holds reserve funds without settling; hold sub-state stays in `payment.hold`.
            self._set_pending()
        else:
            # A declined card leaves the payment open: the payer may try again until it expires.
            # Split sub-states live in `payment.split` and remain pending until `status == "succeeded"`.
            self._set_pending(state_message=(payment_data.get("lastDecline") or {}).get("message"))
        return None

    def _extract_amount_data(self, payment_data):
        if self.provider_code != "timbro":
            return super()._extract_amount_data(payment_data)
        amount = payment_data["amount"]
        return {"amount": float(amount["value"]), "currency_code": amount["currency"]}

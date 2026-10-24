# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.addons.payment_timbro.utils import timbro_money
from odoo.exceptions import UserError

from .checkout_client import ACCEPTED_REFUND_STATUSES, checkout_refund_reference, is_checkout_payment_reference


class PosPayment(models.Model):
    _inherit = "pos.payment"

    @api.model_create_multi
    def create(self, vals_list):
        payments = super().create(vals_list)
        payments._timbro_checkout_verify_collected()
        return payments

    def write(self, vals):
        result = super().write(vals)
        # A synced draft keeps its pending lines, and a later sync of the order only updates them.
        if vals.keys() & {"payment_status", "amount", "transaction_id", "payment_method_id"}:
            self._timbro_checkout_verify_collected()
        return result

    def _timbro_checkout_verify_collected(self):
        """Verify each Checkout line that counts as paid, the way Odoo counts the order's amount paid."""
        collected = self.filtered(
            lambda payment: (
                payment.payment_method_id.payment_provider == "timbro"
                and (not payment.payment_status or payment.payment_status == "done")
            )
        )
        collected.filtered(lambda payment: payment.amount > 0)._timbro_checkout_verify()
        collected.filtered(lambda payment: payment.amount < 0)._timbro_checkout_verify_refund()

    def _timbro_checkout_verify(self):
        """Accept a Checkout line only when Checkout says this line's payment succeeded for its amount.

        The browser reports the outcome, so the server asks Checkout before recording the money.
        """
        for payment in self:
            currency = payment.currency_id
            remote = payment.payment_method_id._timbro_checkout_payment(payment.transaction_id)
            if (
                not is_checkout_payment_reference(remote.get("paymentReference"), payment.session_id.id, payment.uuid)
                or remote.get("status") != "succeeded"
                or remote.get("totalAmount") != timbro_money(currency, payment.amount)
            ):
                raise UserError(
                    self.env._("Timbro Checkout has not confirmed this payment. Review it before recording the sale.")
                )

    def _timbro_checkout_verify_refund(self):
        """Accept a Checkout refund line only when Checkout keeps this line's refund of a sale the order returns."""
        for payment in self:
            currency = payment.currency_id
            remote = payment.payment_method_id._timbro_checkout_refund(payment.transaction_id)
            returned = payment.pos_order_id.refunded_order_id.payment_ids.filtered_domain(
                [
                    ("payment_method_id.payment_provider", "=", "timbro"),
                    ("transaction_id", "=", remote.get("paymentId")),
                ]
            )
            if (
                not returned
                or remote.get("refundReference") != checkout_refund_reference(payment.uuid)
                or remote.get("status") not in ACCEPTED_REFUND_STATUSES
                or remote.get("amount") != timbro_money(currency, -payment.amount)
            ):
                raise UserError(
                    self.env._("Timbro Checkout has not accepted this refund. Review it before recording the return.")
                )

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.exceptions import UserError

from .checkout_client import checkout_amount, is_checkout_payment_reference


class PosPayment(models.Model):
    _inherit = "pos.payment"

    @api.model_create_multi
    def create(self, vals_list):
        payments = super().create(vals_list)
        payments.filtered(
            lambda payment: payment.payment_method_id.payment_provider == "timbro_checkout" and payment.amount > 0
        )._timbro_checkout_verify()
        return payments

    def _timbro_checkout_verify(self):
        """Accept a Checkout line only when Checkout says this line's payment succeeded for its amount.

        The browser reports the outcome, so the server asks Checkout before recording the money.
        """
        for payment in self:
            currency = payment.currency_id
            remote = payment.payment_method_id._timbro_checkout_payment(payment.transaction_id)
            if (
                not is_checkout_payment_reference(remote.get("paymentReference"), payment.uuid)
                or remote.get("status") != "succeeded"
                or remote.get("totalAmount")
                != {"currency": currency.name, "value": checkout_amount(currency, payment.amount)}
            ):
                raise UserError(
                    self.env._("Timbro Checkout no confirma este cobro. Revísalo antes de registrar la venta.")
                )

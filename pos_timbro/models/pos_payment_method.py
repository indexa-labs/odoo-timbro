# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from timbro_payments import TimbroError

from .checkout_client import (
    CHECKOUT_EXPIRES_AFTER_SECONDS,
    checkout_amount,
    checkout_payment_reference,
    describe_error,
)

DGII_PAYMENT_FORMS = [
    ("1", "Efectivo"),
    ("2", "Cheque, transferencia o depósito"),
    ("3", "Tarjeta de crédito o débito"),
    ("4", "Venta a crédito"),
    ("5", "Bonos o certificados de regalo"),
    ("6", "Permuta"),
    ("8", "Otras formas de pago"),
]
DEFAULT_DGII_PAYMENT_FORM_BY_TYPE = {"cash": "1", "bank": "3", "pay_later": "4"}


class PosPaymentMethod(models.Model):
    _inherit = "pos.payment.method"

    timbro_dgii_payment_form = fields.Selection(
        DGII_PAYMENT_FORMS,
        string="Forma de pago para la DGII",
        compute="_compute_timbro_dgii_payment_form",
        store=True,
        precompute=True,
        readonly=False,
        required=True,
        help="Forma de pago que la factura electrónica declara para este método.",
    )

    @api.depends("type")
    def _compute_timbro_dgii_payment_form(self):
        for method in self:
            method.timbro_dgii_payment_form = (
                DEFAULT_DGII_PAYMENT_FORM_BY_TYPE.get(method.type) or method.timbro_dgii_payment_form
            )

    def _get_external_qr_provider_selection(self):
        return [*super()._get_external_qr_provider_selection(), ("timbro_checkout", "Timbro Checkout")]

    def timbro_checkout_create(self, payment_uuid, attempt, amount, tax_included):
        """Create the Checkout payment for one send of a POS payment line; repeating it returns the same payment.

        `tax_included` is the ITBIS inside `amount`; Checkout requires it on an amount-only payment.
        """
        self._timbro_checkout_check_access()
        if not isinstance(attempt, int) or attempt < 1:
            raise UserError(self.env._("El intento de cobro con Checkout no es válido."))
        currency = self.company_id.currency_id
        request = {
            "paymentReference": checkout_payment_reference(payment_uuid, attempt),
            "amount": {"currency": currency.name, "value": checkout_amount(currency, amount)},
            "tax": {"includedAmount": checkout_amount(currency, tax_included)},
            "description": self.name,
            "expiresAfterSeconds": CHECKOUT_EXPIRES_AFTER_SECONDS,
            "checkoutPreferences": {"splits": False, "tips": False},
        }
        return self._timbro_checkout_call(lambda client: client.payments.create(request))

    def timbro_checkout_status(self, payment_id):
        self._timbro_checkout_check_access()
        return self._timbro_checkout_call(lambda client: client.payments.retrieve(payment_id))

    def timbro_checkout_cancel(self, payment_id):
        self._timbro_checkout_check_access()
        return self._timbro_checkout_call(lambda client: client.payments.cancel(payment_id))

    def _timbro_checkout_check_access(self):
        self.ensure_one()
        self.check_access("read")
        if self.payment_provider != "timbro_checkout" or not self.env.user.has_group("point_of_sale.group_pos_user"):
            raise AccessError(self.env._("Este método de pago no cobra con Timbro Checkout."))

    def _timbro_checkout_payment(self, payment_id):
        """Return Checkout's current Payment, read with the company key."""
        self.ensure_one()
        try:
            with self.company_id._timbro_payments_client() as client:
                return client.payments.retrieve(payment_id)
        except TimbroError as error:
            message, action = describe_error(error, self.env)
            raise UserError(self.env._("%(message)s %(action)s", message=message, action=action)) from error

    def _timbro_checkout_call(self, operation):
        try:
            with self.company_id._timbro_payments_client() as client:
                payment = operation(client)
        except TimbroError as error:
            message, action = describe_error(error, self.env)
            raise UserError(self.env._("%(message)s %(action)s", message=message, action=action)) from error
        # A declined attempt keeps the Payment open: `lastDecline` is the newest one, until the payer submits again.
        return {
            "id": payment["id"],
            "status": payment["status"],
            "url": payment["checkout"]["url"],
            "lastDecline": payment.get("lastDecline"),
        }

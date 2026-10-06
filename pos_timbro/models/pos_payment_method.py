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
    ("1", "Cash"),
    ("2", "Check, transfer, or deposit"),
    ("3", "Credit or debit card"),
    ("4", "Credit sale"),
    ("5", "Vouchers or gift certificates"),
    ("6", "Barter"),
    ("8", "Other payment forms"),
]
DEFAULT_DGII_PAYMENT_FORM_BY_TYPE = {"cash": "1", "bank": "3", "pay_later": "4"}


class PosPaymentMethod(models.Model):
    _inherit = "pos.payment.method"

    country_code = fields.Char(related="company_id.account_fiscal_country_id.code")
    l10n_do_payment_form = fields.Selection(
        DGII_PAYMENT_FORMS,
        string="DGII Payment Form",
        compute="_compute_l10n_do_payment_form",
        store=True,
        precompute=True,
        readonly=False,
        help="Payment form the electronic invoice declares for this method.",
    )

    @api.depends("type")
    def _compute_l10n_do_payment_form(self):
        for method in self:
            method.l10n_do_payment_form = (
                DEFAULT_DGII_PAYMENT_FORM_BY_TYPE.get(method.type) or method.l10n_do_payment_form
            )

    def _get_external_qr_provider_selection(self):
        return [*super()._get_external_qr_provider_selection(), ("timbro", "Timbro Checkout")]

    def create_timbro_payment(self, payment_uuid, send_key, amount, tax_included):
        """Create the Checkout payment for one send of a POS payment line; repeating it returns the same payment.

        `tax_included` is the ITBIS inside `amount`; Checkout requires it on an amount-only payment.
        """
        self._timbro_checkout_check_access()
        if not isinstance(send_key, int) or send_key < 1:
            raise UserError(self.env._("The Checkout payment attempt is not valid."))
        currency = self.company_id.currency_id
        request = {
            "paymentReference": checkout_payment_reference(payment_uuid, send_key),
            "amount": {"currency": currency.name, "value": checkout_amount(currency, amount)},
            "tax": {"includedAmount": checkout_amount(currency, tax_included)},
            "description": self.name,
            "expiresAfterSeconds": CHECKOUT_EXPIRES_AFTER_SECONDS,
            "checkoutPreferences": {"splits": False, "tips": False},
        }
        return self._timbro_checkout_call(lambda client: client.payments.create(request))

    def get_timbro_payment(self, payment_id):
        self._timbro_checkout_check_access()
        return self._timbro_checkout_call(lambda client: client.payments.retrieve(payment_id))

    def cancel_timbro_payment(self, payment_id):
        self._timbro_checkout_check_access()
        return self._timbro_checkout_call(lambda client: client.payments.cancel(payment_id))

    def _timbro_checkout_check_access(self):
        self.ensure_one()
        self.check_access("read")
        if self.payment_provider != "timbro" or not self.env.user.has_group("point_of_sale.group_pos_user"):
            raise AccessError(self.env._("This payment method does not charge with Timbro Checkout."))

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

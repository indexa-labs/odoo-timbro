# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models

DGII_PAYMENT_FORMS = [
    ("1", "Cash"),
    ("2", "Check, transfer, or deposit"),
    ("3", "Credit or debit card"),
    ("4", "Credit sale"),
    ("5", "Vouchers or gift certificates"),
    ("6", "Barter"),
    ("8", "Other payment forms"),
]
# Odoo's online payment method (pos_online_payment) collects cards through a payment provider, such as Checkout.
DEFAULT_DGII_PAYMENT_FORM_BY_TYPE = {"cash": "1", "bank": "3", "pay_later": "4", "online": "3"}
DGII_PAYMENT_FORM_BY_JOURNAL_FORM = {
    "cash": "1",
    "bank": "2",
    "card": "3",
    "gift": "5",
    "swap": "6",
    "other": "8",
}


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

    @api.depends("type", "journal_id")
    def _compute_l10n_do_payment_form(self):
        for method in self:
            journal_form = method.journal_id.l10n_do_payment_form if method.country_code == "DO" else False
            if journal_form in DGII_PAYMENT_FORM_BY_JOURNAL_FORM:
                method.l10n_do_payment_form = DGII_PAYMENT_FORM_BY_JOURNAL_FORM[journal_form]
                continue
            method.l10n_do_payment_form = (
                DEFAULT_DGII_PAYMENT_FORM_BY_TYPE.get(method.type) or method.l10n_do_payment_form
            )

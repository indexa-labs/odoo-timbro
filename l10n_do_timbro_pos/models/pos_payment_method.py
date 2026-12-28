# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models
from odoo.addons.l10n_do_fiscal.tools.payment_forms import resolve_payment_form, to_ecf_code

# Odoo's online payment method (pos_online_payment) collects cards through a payment provider, such as Checkout.
DEFAULT_ECF_PAYMENT_FORM_BY_TYPE = {"cash": "1", "bank": "3", "pay_later": "4", "online": "3"}


class PosPaymentMethod(models.Model):
    _inherit = "pos.payment.method"

    def _timbro_ecf_payment_form(self):
        """Return the DGII e-CF FormaPago code ('1'..'8') for this POS payment method."""
        self.ensure_one()
        if self.type == "pay_later" and not self.l10n_do_payment_form:
            return "4"
        form = resolve_payment_form(self)
        return to_ecf_code(form) or DEFAULT_ECF_PAYMENT_FORM_BY_TYPE.get(self.type, "8")

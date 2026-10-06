# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models
from odoo.exceptions import UserError

from .payment_projection import (
    PaymentProjectionError,
    reconciled_fiscal_payment_allocations,
)


class AccountMove(models.Model):
    _inherit = "account.move"

    def _timbro_requires_posting_readiness(self):
        return not self.sudo().pos_order_ids and super()._timbro_requires_posting_readiness()

    def _timbro_is_supported_document(self):
        self.ensure_one()
        if self._l10n_do_pos_is_accounting_only():
            return False
        return super()._timbro_is_supported_document()

    def _timbro_snapshot(self):
        snapshot = super()._timbro_snapshot()
        for move in self:
            if move != self or not snapshot.get("lines"):
                continue
            payments = move.pos_order_ids.mapped("payment_ids").filtered("amount")
            payment_entries = [
                {
                    "method": payment.payment_method_id.l10n_do_payment_form,
                    "amount": payment.amount,
                }
                for payment in payments
            ]
            rounding = move._timbro_cash_rounding()
            cash_rounding = move.currency_id.round(rounding["untaxed"] + rounding["tax"])
            cash_methods = set(
                payments.filtered(lambda payment: payment.payment_method_id.type == "cash").mapped(
                    "payment_method_id.l10n_do_payment_form"
                )
            )
            if cash_rounding and len(cash_methods) == 1:
                payment_entries.append({"method": cash_methods.pop(), "amount": -cash_rounding})
            try:
                fiscal_allocations = reconciled_fiscal_payment_allocations(
                    payment_entries,
                    snapshot["amount_total"],
                )
            except PaymentProjectionError as error:
                raise UserError(
                    self.env._(
                        "The order's payments cannot be shown in the fiscal payment table: %(error)s",
                        error=str(error),
                    )
                ) from error
            if fiscal_allocations:
                snapshot["payment_allocations"] = fiscal_allocations
        return snapshot

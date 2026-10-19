# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging

from odoo import models
from odoo.exceptions import UserError

from .payment_projection import (
    PaymentProjectionError,
    reconciled_fiscal_payment_allocations,
)

_logger = logging.getLogger(__name__)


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
                        "The order's payments cannot be shown in the invoice's table of payment forms: %(error)s",
                        error=str(error),
                    )
                ) from error
            if fiscal_allocations:
                snapshot["payment_allocations"] = fiscal_allocations
        return snapshot

    def _timbro_item_name(self, line):
        # Odoo invoices a register sale under the product's sales description; the ticket names it with its options.
        return line.pos_order_line_id.full_product_name or super()._timbro_item_name(line)

    def _action_invoice_ready_to_be_sent(self):
        """Deliver a POS e-CF whose native deferred attempt ran before its files were archived."""
        result = super()._action_invoice_ready_to_be_sent()
        for move in self.sudo():
            orders = move.pos_order_ids
            if not orders or move.is_move_sent or move.is_being_sent or orders.filtered("defer_invoice_pdf"):
                continue
            move._timbro_pos_deliver_when_ready()
        return result

    def _timbro_pos_deliver_when_ready(self):
        """Send through the company's sender choice, or leave a note on the invoice when nothing can be sent."""
        self.ensure_one()
        if not self.partner_id.email:
            self.message_post(
                body=self.env._("The e-CF is ready, but the customer has no email address. Use Send to deliver it.")
            )
            return
        try:
            with self.env.cr.savepoint():
                self.with_context(skip_invoice_sync=True)._generate_and_send(allow_fallback_pdf=False)
        except Exception as error:  # noqa: BLE001 - a delivery failure must not undo the fiscal archive
            _logger.warning("POS e-CF delivery of %s failed: %s", self.display_name, error)
            self.message_post(
                body=self.env._(
                    "The e-CF is ready, but it could not be sent automatically: %(error)s Use Send to try again.",
                    error=str(error),
                )
            )

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import uuid

from odoo import api, models
from odoo.exceptions import LockError, UserError

PROVIDER = "timbro"
# The QR a kiosk shows is a payment line the server holds while the customer pays, in the register's QR status.
PENDING = "waitingScan"
CLOSED_STATUSES = frozenset({"canceled", "expired"})
PAID_STATES = frozenset({"paid", "done"})


class PosOrder(models.Model):
    _inherit = "pos.order"

    @api.model
    def _check_pos_order_payment(self, device_type, order, payment):
        # The kiosk never reports a Checkout payment: the server records it once Checkout confirms it.
        methods = self.env["pos.payment.method"]
        return [
            line
            for line in super()._check_pos_order_payment(device_type, order, payment)
            if methods.browse(line[2].get("payment_method_id") or []).payment_provider != PROVIDER
        ]

    def _timbro_kiosk_pending(self):
        self.ensure_one()
        return self.payment_ids.filtered(
            lambda payment: payment.payment_method_id.payment_provider == PROVIDER and payment.payment_status == PENDING
        )

    def _timbro_kiosk_lock(self):
        """Lock the order against Checkout's webhook and the kiosk's other requests; return whether it is locked."""
        try:
            self.lock_for_update()
        except LockError:
            return False
        self.invalidate_recordset()
        return True

    def _timbro_kiosk_show_qr(self, method):
        """Create a Checkout payment of this kiosk order's total for its QR; return it, or `{"paid": True}`.

        The order's earlier QR is canceled first, so the customer never has two to pay. If they paid it, it pays the
        order.
        """
        self.ensure_one()
        if not self._timbro_kiosk_lock():
            raise UserError(self.env._("We are still checking your payment. Try again in a moment."))
        self._timbro_kiosk_close_qr()
        if self.state in PAID_STATES:
            return {"paid": True}
        if self.state != "draft" or self._timbro_kiosk_pending():
            raise UserError(self.env._("We are still checking your payment. Try again in a moment."))
        line_uuid = str(uuid.uuid4())
        # The amount and its taxes are the server's prices, never the kiosk's.
        payment = method.create_timbro_payment(self.session_id.id, line_uuid, 1, self.amount_total, self.amount_tax)
        self.add_payment(
            {
                "pos_order_id": self.id,
                "payment_method_id": method.id,
                "amount": self.amount_total,
                "transaction_id": payment["id"],
                "uuid": line_uuid,
                "payment_status": PENDING,
            }
        )
        return payment

    def _timbro_kiosk_check_qr(self):
        """Follow Checkout's payment of this kiosk order's QR; return it with whether the order is paid."""
        self.ensure_one()
        if not self._timbro_kiosk_lock():
            # Another request is paying the order with this payment right now.
            return {"status": "processing", "paid": False}
        pending = self._timbro_kiosk_pending()[:1]
        if not pending:
            paid = self.state in PAID_STATES
            return {"status": "succeeded" if paid else "canceled", "paid": paid}
        method = pending.payment_method_id
        payment = method._timbro_checkout_payment(pending.transaction_id)
        self._timbro_kiosk_follow(pending, payment)
        return {**method._timbro_payment_projection(payment), "paid": self.state in PAID_STATES}

    def _timbro_kiosk_close_qr(self):
        """Cancel this kiosk order's open QR; a payment the customer already made pays the order instead."""
        self.ensure_one()
        for pending in self._timbro_kiosk_pending():
            payment = pending.payment_method_id._timbro_checkout(
                lambda client, payment_id=pending.transaction_id: client.payments.cancel(payment_id)
            )
            self._timbro_kiosk_follow(pending, payment)

    def _timbro_kiosk_follow(self, pending, payment):
        """Pay the order with its QR line `pending` once Checkout's `payment` succeeded, or drop a closed one."""
        if payment["status"] == "succeeded":
            # pos_timbro asks Checkout itself before the line counts as paid.
            pending.payment_status = "done"
            self.amount_paid = self._compute_amount_paid()
            self._process_saved_order(False)
            self._send_payment_result("Success")
        elif payment["status"] in CLOSED_STATUSES:
            pending.unlink()

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models

from .checkout_client import checkout_payment_session_id


class ResCompany(models.Model):
    _inherit = "res.company"

    def _timbro_checkout_updated(self, data, *, refund):
        result = super()._timbro_checkout_updated(data, refund=refund)
        if refund:
            if data.get("status") == "declined":
                self._timbro_checkout_refund_declined(data["id"])
            return result
        session = (
            self.env["pos.session"].browse(checkout_payment_session_id(data.get("paymentReference")) or []).exists()
        )
        if session.company_id == self and session.state != "closed":
            # The register waiting for this payment asks Checkout for its status at once.
            session.config_id._notify("TIMBRO_CHECKOUT_PAYMENT", {"id": data["id"]})
        return result

    def _timbro_checkout_refund_declined(self, refund_id):
        """Tell the business that Timbro declined a refund the register recorded, so it returns the money itself."""
        returns = self.env["pos.payment"].search(
            [
                ("transaction_id", "=", refund_id),
                ("payment_method_id.payment_provider", "=", "timbro"),
                ("company_id", "=", self.id),
                ("amount", "<", 0),
            ]
        )
        for order in returns.pos_order_id:
            order.message_post(
                body=self.env._(
                    "Timbro did not approve the Checkout refund of this return. Refund the customer another way."
                )
            )

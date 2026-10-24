# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging

from odoo import models
from odoo.exceptions import UserError

from .pos_order import PENDING

_logger = logging.getLogger(__name__)


class ResCompany(models.Model):
    _inherit = "res.company"

    def _timbro_checkout_updated(self, data, *, refund):
        result = super()._timbro_checkout_updated(data, refund=refund)
        if refund or data.get("status") != "succeeded":
            return result
        pending = self.env["pos.payment"].search(
            [
                ("transaction_id", "=", data["id"]),
                ("payment_method_id.payment_provider", "=", "timbro"),
                ("payment_status", "=", PENDING),
                ("company_id", "=", self.id),
                ("pos_order_id.source", "=", "kiosk"),
            ]
        )
        for order in pending.pos_order_id:
            # The sale is recorded even when the kiosk has moved on; the kiosk follows the payment too.
            try:
                with self.env.cr.savepoint():
                    order._timbro_kiosk_check_qr()
            except UserError as error:
                _logger.warning("Kiosk order %s not paid with Checkout payment %s: %s", order.id, data["id"], error)
                order.message_post(
                    body=self.env._(
                        "Timbro Checkout collected this kiosk order's payment, but Odoo could not record the sale: "
                        "%(error)s",
                        error=error.args[0],
                    )
                )
        return result

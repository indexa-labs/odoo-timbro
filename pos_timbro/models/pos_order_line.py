# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import _, fields, models
from odoo.exceptions import UserError


class PosOrderLine(models.Model):
    _inherit = "pos.order.line"

    timbro_checkout_tip = fields.Boolean(string="Propina Checkout", readonly=True, copy=False)
    timbro_checkout_tip_attempt_id = fields.Many2one(
        "pos_timbro.checkout_attempt",
        string="Intento de propina Checkout",
        readonly=True,
        copy=False,
        ondelete="restrict",
        check_company=True,
    )

    def _prepare_refund_data(self, refund_order):
        values = super()._prepare_refund_data(refund_order)
        if self.timbro_checkout_tip:
            values.update(
                {
                    "timbro_checkout_tip": True,
                    "timbro_checkout_tip_attempt_id": self.timbro_checkout_tip_attempt_id.id,
                }
            )
        return values

    def write(self, vals):
        if not self.env.context.get("timbro_checkout_internal"):
            if any(line.order_id._timbro_checkout_active_attempt() for line in self):
                raise UserError(_("Las líneas no se pueden modificar mientras Checkout tiene una autorización activa."))
        return super().write(vals)

    def unlink(self):
        if any(line.order_id._timbro_checkout_active_attempt() for line in self):
            raise UserError(_("Las líneas no se pueden eliminar mientras Checkout tiene una autorización activa."))
        return super().unlink()

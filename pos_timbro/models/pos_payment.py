# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class PosPayment(models.Model):
    _inherit = "pos.payment"

    timbro_checkout_allocation_id = fields.Char(string="Asignación Checkout", readonly=True, copy=False, index=True)
    _checkout_allocation_unique = models.Constraint(
        "unique(timbro_checkout_allocation_id)",
        "Una asignación Checkout solo puede crear un pago POS.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.context.get("timbro_checkout_internal"):
            order_ids = {vals.get("pos_order_id") for vals in vals_list if vals.get("pos_order_id")}
            orders = self.env["pos.order"].browse(list(order_ids)).exists()
            if any(order._timbro_checkout_active_attempt() for order in orders):
                raise UserError(_("Los pagos no se pueden modificar mientras Checkout tiene una autorización activa."))
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.context.get("timbro_checkout_internal") and any(
            payment.pos_order_id._timbro_checkout_active_attempt() for payment in self
        ):
            raise UserError(_("Los pagos no se pueden modificar mientras Checkout tiene una autorización activa."))
        return super().write(vals)

    def unlink(self):
        if not self.env.context.get("timbro_checkout_internal") and any(
            payment.pos_order_id._timbro_checkout_active_attempt() for payment in self
        ):
            raise UserError(_("Los pagos no se pueden eliminar mientras Checkout tiene una autorización activa."))
        return super().unlink()

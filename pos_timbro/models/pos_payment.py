# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError


class PosPayment(models.Model):
    _inherit = "pos.payment"

    timbro_checkout_allocation_id = fields.Char(string="Asignación Checkout", readonly=True, copy=False, index=True)
    _checkout_allocation_unique = models.Constraint(
        "unique(timbro_checkout_allocation_id)",
        "Una asignación Checkout solo puede crear un pago POS.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        default_allocation = self.default_get(["timbro_checkout_allocation_id"]).get("timbro_checkout_allocation_id")
        if any(vals.get("timbro_checkout_allocation_id", default_allocation) for vals in vals_list):
            if not (self.env.su and self.env.context.get("timbro_checkout_internal")):
                raise AccessError(self.env._("Checkout allocations are recorded by payment reconciliation."))
            self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro", "pos_timbro")
        if not (self.env.su and self.env.context.get("timbro_checkout_internal")):
            default_order_id = self.default_get(["pos_order_id"]).get("pos_order_id")
            order_ids = {vals.get("pos_order_id", default_order_id) for vals in vals_list} - {False, None}
            orders = self.env["pos.order"].browse(list(order_ids)).exists()
            if any(order._timbro_checkout_active_attempt() for order in orders):
                raise UserError(
                    self.env._("Los pagos no se pueden modificar mientras Checkout tiene una autorización activa.")
                )
        return super().create(vals_list)

    def write(self, vals):
        if "timbro_checkout_allocation_id" in vals:
            if not (self.env.su and self.env.context.get("timbro_checkout_internal")):
                raise AccessError(self.env._("Checkout allocations are recorded by payment reconciliation."))
            self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro", "pos_timbro")
        if not (self.env.su and self.env.context.get("timbro_checkout_internal")) and any(
            payment.pos_order_id._timbro_checkout_active_attempt() for payment in self
        ):
            raise UserError(
                self.env._("Los pagos no se pueden modificar mientras Checkout tiene una autorización activa.")
            )
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_if_checkout_active(self):
        if not (self.env.su and self.env.context.get("timbro_checkout_internal")) and any(
            payment.pos_order_id._timbro_checkout_active_attempt() for payment in self
        ):
            raise UserError(
                self.env._("Los pagos no se pueden eliminar mientras Checkout tiene una autorización activa.")
            )

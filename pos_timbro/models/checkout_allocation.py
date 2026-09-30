# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models


class CheckoutAllocation(models.Model):
    _name = "pos_timbro.checkout_allocation"
    _description = "Asignación capturada de Timbro Checkout"
    _order = "id"
    _check_company_auto = True

    attempt_id = fields.Many2one(
        "pos_timbro.checkout_attempt",
        required=True,
        ondelete="restrict",
        index=True,
        check_company=True,
    )
    order_id = fields.Many2one(related="attempt_id.order_id", store=True, index=True, readonly=True)
    company_id = fields.Many2one(related="attempt_id.company_id", store=True, index=True, readonly=True)
    allocation_id = fields.Char(required=True, readonly=True, copy=False, index=True)
    amount = fields.Monetary(currency_field="currency_id", required=True, readonly=True, copy=False)
    currency_id = fields.Many2one(related="attempt_id.currency_id", store=True, readonly=True)
    payment_method_summary = fields.Json(readonly=True, copy=False)
    pos_payment_id = fields.Many2one(
        "pos.payment",
        readonly=True,
        copy=False,
        ondelete="restrict",
        check_company=True,
    )

    _unique_allocation = models.Constraint(
        "unique(attempt_id, allocation_id)",
        "A captured Checkout allocation cannot be applied twice.",
    )
    _unique_payment = models.Constraint(
        "unique(pos_payment_id)",
        "An Odoo payment can belong to only one captured allocation.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro", "pos_timbro")
        return super().create(vals_list)

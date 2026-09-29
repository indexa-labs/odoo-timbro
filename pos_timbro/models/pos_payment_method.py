# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models

DGII_PAYMENT_FORMS = [
    ("1", "Efectivo"),
    ("2", "Cheque, transferencia o depósito"),
    ("3", "Tarjeta de crédito o débito"),
    ("4", "Venta a crédito"),
    ("5", "Bonos o certificados de regalo"),
    ("6", "Permuta"),
    ("8", "Otras formas de pago"),
]
DEFAULT_DGII_PAYMENT_FORM_BY_TYPE = {"cash": "1", "bank": "3", "pay_later": "4"}


class PosPaymentMethod(models.Model):
    _inherit = "pos.payment.method"

    timbro_checkout_dedicated = fields.Boolean(
        string="Método Checkout dedicado",
        help="Este método bancario solo recibe asignaciones capturadas por Checkout Timbro.",
    )
    timbro_dgii_payment_form = fields.Selection(
        DGII_PAYMENT_FORMS,
        string="Forma de pago para la DGII",
        compute="_compute_timbro_dgii_payment_form",
        store=True,
        precompute=True,
        readonly=False,
        required=True,
        help="Forma de pago que la factura electrónica declara para este método.",
    )

    @api.depends("type")
    def _compute_timbro_dgii_payment_form(self):
        for method in self:
            method.timbro_dgii_payment_form = (
                DEFAULT_DGII_PAYMENT_FORM_BY_TYPE.get(method.type) or method.timbro_dgii_payment_form
            )

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models
from odoo.addons.timbro.models.client import error_text
from odoo.exceptions import UserError
from timbro_invoices import TimbroError

DOCUMENT_TYPES = [
    ("E31", "Factura de Crédito Fiscal (E31)"),
    ("E32", "Factura de Consumo (E32)"),
    ("E33", "Nota de Débito (E33)"),
    ("E34", "Nota de Crédito (E34)"),
    ("E41", "Comprobante de Compras (E41)"),
    ("E43", "Comprobante para Gastos Menores (E43)"),
    ("E44", "Comprobante para Regímenes Especiales (E44)"),
    ("E45", "Comprobante Gubernamental (E45)"),
    ("E46", "Comprobante para Exportaciones (E46)"),
    ("E47", "Comprobante para Pagos al Exterior (E47)"),
]


class SequenceRecord(models.TransientModel):
    """Record in Timbro an e-NCF sequence the DGII granted, through an integration approved for live mode."""

    _name = "l10n_do_timbro.sequence.record"
    _description = "Record an e-NCF sequence"

    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    document_type = fields.Selection(DOCUMENT_TYPES, string="e-CF type", required=True)
    first_number = fields.Integer(required=True)
    last_number = fields.Integer(required=True)
    expires_on = fields.Date(string="Expires on")

    def action_record(self):
        self.ensure_one()
        integration = self.company_id._timbro_integration()
        integration._assert_administrator()
        if not integration.can_record_sequences:
            raise UserError(self.env._("Turn on live mode for this integration in Timbro first."))
        if not 0 < self.first_number <= self.last_number:
            raise UserError(self.env._("The first number must be positive and not greater than the last one."))
        request = {
            "documentType": self.document_type,
            "firstNumber": self.first_number,
            "lastNumber": self.last_number,
            "expiresOn": fields.Date.to_string(self.expires_on) if self.expires_on else None,
        }
        try:
            business = self.company_id._timbro_invoices_client().business.record_sequence(request)
        except TimbroError as error:
            raise UserError(error_text(error, self.env)) from error
        integration._apply_business(business)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Sequence recorded"),
                "message": self.env._("Timbro confirms it with the DGII. The checklist shows when it is ready."),
                "type": "success",
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

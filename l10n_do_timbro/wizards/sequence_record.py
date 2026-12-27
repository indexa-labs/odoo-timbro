# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models
from odoo.addons.timbro.models.client import error_text
from odoo.exceptions import UserError
from timbro_sdk import TimbroError

from ..mapping import SUPPORTED_DOCUMENT_TYPES
from ..models.client import APPLICATION


class SequenceRecord(models.TransientModel):
    """Record in Timbro an e-NCF sequence the DGII granted, through an integration approved for live mode."""

    _name = "l10n_do_timbro.sequence.record"
    _description = "Record an e-NCF sequence"

    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    document_type_id = fields.Many2one(
        "l10n_latam.document.type",
        string="e-CF type",
        required=True,
        domain=[
            ("country_id.code", "=", "DO"),
            ("doc_code_prefix", "in", [f"E{code}" for code in sorted(SUPPORTED_DOCUMENT_TYPES)]),
        ],
    )
    first_number = fields.Integer(required=True)
    last_number = fields.Integer(required=True)
    expires_on = fields.Date(string="Expires on")

    def action_record(self):
        self.ensure_one()
        integration = self.company_id._timbro_integration()
        integration._assert_administrator()
        # Live mode for an integration is approved with `sequences:live`, the scope that records sequences.
        if integration.mode != "live":
            raise UserError(self.env._("Turn on live mode for this integration in Timbro first."))
        if not 0 < self.first_number <= self.last_number:
            raise UserError(self.env._("The first number must be positive and not greater than the last one."))
        request = {
            "sequences": [
                {
                    "documentType": self.document_type_id.doc_code_prefix,
                    "firstNumber": self.first_number,
                    "lastNumber": self.last_number,
                    "expiresOn": fields.Date.to_string(self.expires_on) if self.expires_on else None,
                }
            ]
        }
        try:
            recording = self.company_id._timbro_admin_client(application=APPLICATION).business.record_sequences(request)
        except TimbroError as error:
            raise UserError(error_text(error, self.env)) from error
        integration._apply_business(recording["business"])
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

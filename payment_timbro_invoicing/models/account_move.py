# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models


class AccountMove(models.Model):
    _inherit = "account.move"

    def _timbro_accepted(self):
        result = super()._timbro_accepted()
        notes = self.filtered(lambda move: move.move_type == "out_refund" and move.reversed_entry_id)
        if notes:
            self.env["payment.transaction"].sudo().search(
                [
                    ("provider_code", "=", "timbro"),
                    ("operation", "=", "refund"),
                    ("source_transaction_id.invoice_ids", "in", notes.reversed_entry_id.ids),
                    "|",
                    ("invoice_ids", "=", False),
                    ("invoice_ids", "in", notes.ids),
                ]
            )._timbro_attach_credit_note()
        return result

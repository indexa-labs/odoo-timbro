# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError

# Sales e-CF that an E33 debit note can correct.
DEBITABLE_DOCUMENT_CODES = frozenset({"31", "32", "34", "44", "45", "46"})


class AccountDebitNote(models.TransientModel):
    _inherit = "account.debit.note"

    l10n_do_adjustment_applies = fields.Boolean(
        string="e-CF Correction Applies", compute="_compute_l10n_do_adjustment_applies"
    )
    # The DGII allows a debit note to correct the text or the amounts, never to cancel.
    l10n_do_adjustment_correction = fields.Selection(
        [("correct_text", "Correct Text"), ("correct_amounts", "Correct Amounts")],
        string="Correction Type",
        default="correct_amounts",
    )

    @api.depends("move_ids")
    def _compute_l10n_do_adjustment_applies(self):
        for wizard in self:
            wizard.l10n_do_adjustment_applies = bool(wizard.move_ids) and all(
                move.country_code == "DO"
                and move.move_type in ("out_invoice", "out_refund")
                and move._l10n_do_document_code() in DEBITABLE_DOCUMENT_CODES
                for move in wizard.move_ids
            )

    @api.constrains("reason", "move_ids")
    def _check_l10n_do_adjustment_reason(self):
        # DGII RazonModificacion allows 90 characters.
        if any(wizard.l10n_do_adjustment_applies and len((wizard.reason or "").strip()) > 90 for wizard in self):
            raise ValidationError(self.env._("The DGII allows up to 90 characters in the reason. Shorten it."))

    def _prepare_default_values(self, move):
        values = super()._prepare_default_values(move)
        if self.l10n_do_adjustment_applies:
            values.update(
                {
                    "l10n_do_adjustment_correction": self.l10n_do_adjustment_correction,
                    "l10n_do_adjustment_reason": (self.reason or "").strip(),
                }
            )
        return values

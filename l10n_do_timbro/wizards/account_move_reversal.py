# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError

# Sales e-CF that an E34 credit note can correct.
CREDITABLE_DOCUMENT_CODES = frozenset({"31", "32", "33", "44", "45", "46"})


class AccountMoveReversal(models.TransientModel):
    _inherit = "account.move.reversal"

    l10n_do_adjustment_applies = fields.Boolean(
        string="e-CF Correction Applies", compute="_compute_l10n_do_adjustment_applies"
    )
    l10n_do_adjustment_correction = fields.Selection(
        [("cancel", "Cancel"), ("correct_text", "Correct Text"), ("correct_amounts", "Correct Amounts")],
        string="Correction Type",
        default="cancel",
        help="Choose “Cancel” when the credit note reverses the whole invoice. Choose “Correct Amounts” if you are "
        "crediting only part of it, or “Correct Text” to fix its wording.",
    )

    @api.depends("move_ids")
    def _compute_l10n_do_adjustment_applies(self):
        for wizard in self:
            wizard.l10n_do_adjustment_applies = bool(wizard.move_ids) and all(
                move.country_code == "DO"
                and move.move_type == "out_invoice"
                and move._l10n_do_document_code() in CREDITABLE_DOCUMENT_CODES
                for move in wizard.move_ids
            )

    @api.constrains("reason", "move_ids")
    def _check_l10n_do_adjustment_reason(self):
        # DGII RazonModificacion allows 90 characters.
        if any(wizard.l10n_do_adjustment_applies and len((wizard.reason or "").strip()) > 90 for wizard in self):
            raise ValidationError(self.env._("The DGII allows up to 90 characters in the reason. Shorten it."))

    def _prepare_default_reversal(self, move):
        values = super()._prepare_default_reversal(move)
        if self.l10n_do_adjustment_applies:
            values.update(
                {
                    "l10n_do_adjustment_correction": self.l10n_do_adjustment_correction,
                    "l10n_do_adjustment_reason": (self.reason or "").strip(),
                }
            )
        return values

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models

from ..mapping import ADJUSTMENT_CORRECTIONS, CORRECTABLE_SALE_DOCUMENT_TYPES

# Sales e-CF that an E34 credit note can correct.
CREDITABLE_DOCUMENT_CODES = CORRECTABLE_SALE_DOCUMENT_TYPES | {"33"}


class AccountMoveReversal(models.TransientModel):
    _name = "account.move.reversal"
    _inherit = ["account.move.reversal", "l10n_do_timbro.adjustment.wizard"]

    _l10n_do_adjustable_move_types = ("out_invoice",)
    _l10n_do_adjustable_codes = CREDITABLE_DOCUMENT_CODES

    l10n_do_adjustment_correction = fields.Selection(
        ADJUSTMENT_CORRECTIONS,
        string="Correction Type",
        default="cancel",
        help="Choose “Cancel” when the credit note reverses the whole invoice. Choose “Correct Amounts” if you are "
        "crediting only part of it, or “Correct Text” to fix its wording.",
    )

    def _prepare_default_reversal(self, move):
        values = super()._prepare_default_reversal(move)
        values.update(self._l10n_do_adjustment_values())
        return values

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models

from ..mapping import ADJUSTMENT_CORRECTIONS, CORRECTABLE_SALE_DOCUMENT_TYPES

# Sales e-CF that an E33 debit note can correct.
DEBITABLE_DOCUMENT_CODES = CORRECTABLE_SALE_DOCUMENT_TYPES | {"34"}


class AccountDebitNote(models.TransientModel):
    _name = "account.debit.note"
    _inherit = ["account.debit.note", "l10n_do_timbro.adjustment.wizard"]

    _l10n_do_adjustable_move_types = ("out_invoice", "out_refund")
    _l10n_do_adjustable_codes = DEBITABLE_DOCUMENT_CODES

    # The DGII allows a debit note to correct the text or the amounts, never to cancel.
    l10n_do_adjustment_correction = fields.Selection(
        [correction for correction in ADJUSTMENT_CORRECTIONS if correction[0] != "cancel"],
        string="Correction Type",
        default="correct_amounts",
    )

    def _prepare_default_values(self, move):
        values = super()._prepare_default_values(move)
        values.update(self._l10n_do_adjustment_values())
        return values

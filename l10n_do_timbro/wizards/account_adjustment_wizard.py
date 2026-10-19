# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class AdjustmentWizard(models.AbstractModel):
    """The e-CF correction that the credit and debit note wizards record on the notes they create."""

    _name = "l10n_do_timbro.adjustment.wizard"
    _description = "e-CF correction of a credit or debit note"

    _l10n_do_adjustable_move_types = ()
    _l10n_do_adjustable_codes = frozenset()

    l10n_do_adjustment_applies = fields.Boolean(
        string="e-CF Correction Applies", compute="_compute_l10n_do_adjustment_applies"
    )

    @api.depends("move_ids")
    def _compute_l10n_do_adjustment_applies(self):
        for wizard in self:
            wizard.l10n_do_adjustment_applies = bool(wizard.move_ids) and all(
                move.country_code == "DO"
                and move.move_type in wizard._l10n_do_adjustable_move_types
                and move.l10n_latam_document_type_id_code in wizard._l10n_do_adjustable_codes
                for move in wizard.move_ids
            )

    @api.constrains("reason", "move_ids")
    def _check_l10n_do_adjustment_reason(self):
        # DGII RazonModificacion allows 90 characters.
        if any(wizard.l10n_do_adjustment_applies and len((wizard.reason or "").strip()) > 90 for wizard in self):
            raise ValidationError(self.env._("The DGII allows up to 90 characters in the reason. Shorten it."))

    def _l10n_do_adjustment_values(self):
        """The values a note takes from this wizard when it corrects an e-CF; none otherwise."""
        if not self.l10n_do_adjustment_applies:
            return {}
        return {
            "l10n_do_adjustment_correction": self.l10n_do_adjustment_correction,
            "l10n_do_adjustment_reason": (self.reason or "").strip(),
        }

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models
from odoo.exceptions import AccessDenied

# An E-series sale keeps its document type; uninstalling would drop the sale's fiscal family.
_POS_ORDER_HISTORY_FIELDS = ("l10n_do_document_code",)


class PosTimbroModuleLifecycle(models.Model):
    _inherit = "ir.module.module"

    def _timbro_assert_no_pos_retained_history(self):
        if not self.env.is_system():
            raise AccessDenied()
        if self.sudo()._timbro_model_has_fields("pos.order", _POS_ORDER_HISTORY_FIELDS):
            self._l10n_do_fiscal_raise_retention_error()

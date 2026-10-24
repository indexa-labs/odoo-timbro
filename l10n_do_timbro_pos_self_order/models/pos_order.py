# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models


class PosOrder(models.Model):
    _inherit = "pos.order"

    def _load_pos_self_data_fields(self, config):
        # The kiosk prints the accepted e-CF on its ticket, as the register does.
        return [*super()._load_pos_self_data_fields(config), "timbro_fiscal_state", "timbro_receipt_identity"]

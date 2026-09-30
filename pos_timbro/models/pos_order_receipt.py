# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models


class PosOrderReceipt(models.AbstractModel):
    _inherit = "pos.order.receipt"

    def order_receipt_generate_data(self, basic_receipt=False):
        data = super().order_receipt_generate_data(basic_receipt)
        url = self.state == "draft" and self.checkout_url
        data["extra_data"]["timbro_checkout_qr"] = self._order_receipt_generate_qr_code(url) if url else False
        data["extra_data"]["timbro_fiscal_status"] = (
            self.l10n_do_pos_fiscal_family == "e"
            and (not self.is_refund or bool(self.timbro_source_id))
            and self.timbro_fiscal_state
        )
        data["extra_data"]["timbro_fiscal_number"] = self.timbro_receipt_fiscal_number
        return data

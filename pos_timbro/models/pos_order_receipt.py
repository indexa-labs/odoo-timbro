# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models

RECEIPT_FISCAL_STATUS = {
    "fiscal_issued": "issued",
    "fiscal_unknown": "pending",
    "fiscal_pending": "pending",
    "action_required": "pending",
}


class PosOrderReceipt(models.AbstractModel):
    _inherit = "pos.order.receipt"

    def order_receipt_generate_data(self, basic_receipt=False):
        data = super().order_receipt_generate_data(basic_receipt)
        url = self.state == "draft" and self.checkout_url
        data["extra_data"]["timbro_checkout_qr"] = self._order_receipt_generate_qr_code(url) if url else False
        data["extra_data"]["timbro_fiscal_status"] = (
            not self.is_refund and RECEIPT_FISCAL_STATUS.get(self.timbro_fiscal_state, False)
        )
        return data

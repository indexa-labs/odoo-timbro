# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models


class PosOrderReceipt(models.AbstractModel):
    _inherit = "pos.order.receipt"

    def order_receipt_generate_data(self, basic_receipt=False):
        data = super().order_receipt_generate_data(basic_receipt)
        data["extra_data"]["timbro_fiscal_status"] = self.l10n_do_pos_fiscal_family == "e" and self.timbro_fiscal_state
        if identity := self.timbro_receipt_identity:
            data["extra_data"]["timbro_identity"] = identity
            data["image"]["timbro_verification_qr"] = self._order_receipt_generate_qr_code(identity["url"])
            # The accepted e-CF is the invoice, so the receipt does not offer to request one.
            data["conditions"]["use_self_invoicing"] = False
            if identity["buyer_name"]:
                # The fiscal header names the buyer as the e-CF does.
                data["partner"] = False
            for line in data["lines"]:
                if line["uuid"] in identity["exempt_lines"]:
                    line["product_data"] = {
                        **line["product_data"],
                        "display_name": f"E {line['product_data']['display_name']}",
                    }
        return data

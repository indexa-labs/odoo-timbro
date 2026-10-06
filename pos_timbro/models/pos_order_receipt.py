# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import UTC
from zoneinfo import ZoneInfo

from odoo import models

# The DGII prints the signing time in Dominican time, whatever the user's or server's time zone.
DOMINICAN_TIME = ZoneInfo("America/Santo_Domingo")


class PosOrderReceipt(models.AbstractModel):
    _inherit = "pos.order.receipt"

    def order_receipt_generate_data(self, basic_receipt=False):
        data = super().order_receipt_generate_data(basic_receipt)
        data["extra_data"]["timbro_fiscal_status"] = (
            self.l10n_do_pos_fiscal_family == "e"
            and (not self.is_refund or bool(self.timbro_source_id))
            and self.timbro_fiscal_state
        )
        data["extra_data"]["timbro_fiscal_number"] = self.timbro_receipt_fiscal_number
        # The printed e-CF carries the DGII QR, the security code, and the signing time.
        document = self if self.timbro_source_id else self.account_move
        signed = data["extra_data"]["timbro_fiscal_status"] == "fiscal_issued" and document.timbro_verification_url
        data["extra_data"]["timbro_security_code"] = signed and document.timbro_security_code
        data["extra_data"]["timbro_signed_at"] = (
            signed
            and document.timbro_signed_at
            and document.timbro_signed_at.replace(tzinfo=UTC).astimezone(DOMINICAN_TIME).strftime("%d-%m-%Y %H:%M:%S")
        )
        data["image"]["timbro_verification_qr"] = signed and self._order_receipt_generate_qr_code(
            document.timbro_verification_url
        )
        return data

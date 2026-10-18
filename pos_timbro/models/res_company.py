# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models


class ResCompany(models.Model):
    _inherit = "res.company"

    def _timbro_handle_webhook_event(self, event):
        result = super()._timbro_handle_webhook_event(event)
        if event["type"].startswith("payment."):
            # Registers waiting for this payment ask Checkout for its status at once.
            sessions = self.env["pos.session"].search([("company_id", "=", self.id), ("state", "!=", "closed")])
            for config in sessions.config_id:
                config._notify("TIMBRO_CHECKOUT_PAYMENT", {"id": event["data"]["id"]})
        return result

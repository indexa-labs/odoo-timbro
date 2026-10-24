# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.fields import Domain


class PosPaymentMethod(models.Model):
    _inherit = "pos.payment.method"

    @api.model
    def _load_pos_self_data_domain(self, data):
        # The kiosk collects Timbro Checkout with its QR method. Odoo's kiosk also offers every online method of the
        # register, so one that collects through Timbro, would offer Checkout twice.
        domain = super()._load_pos_self_data_domain(data)
        config = data["pos.config"]
        if config.self_ordering_mode != "kiosk":
            return domain
        # The kiosk loads its data without access to payment providers, and the loader drops a model it cannot read.
        timbro_online = config.sudo().payment_method_ids.filtered(
            lambda method: method.type == "online" and "timbro" in method.online_payment_provider_ids.mapped("code")
        )
        return Domain.AND([domain, Domain("id", "not in", timbro_online.ids)])

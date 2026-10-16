# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class PaymentProvider(models.Model):
    _inherit = "payment.provider"

    code = fields.Selection(selection_add=[("timbro", "Timbro Checkout")], ondelete={"timbro": "set default"})
    timbro_setup_heading = fields.Char(related="company_id.timbro_setup_heading")

    def _compute_feature_support_fields(self):
        result = super()._compute_feature_support_fields()
        self.filtered(lambda provider: provider.code == "timbro").update({"support_refund": "partial"})
        return result

    def _get_supported_currencies(self):
        supported = super()._get_supported_currencies()
        if self.code == "timbro":
            return supported.filtered(lambda currency: currency.name == "DOP")
        return supported

    def _get_default_payment_method_codes(self):
        self.ensure_one()
        if self.code != "timbro":
            return super()._get_default_payment_method_codes()
        return {"card"}

    def _timbro_sync_mode(self):
        """Checkout charges in the mode of the company's Timbro integration; the provider shows the same mode."""
        for provider in self.filtered(lambda provider: provider.code == "timbro"):
            provider.is_live = provider.company_id._timbro_integration().mode == "live"

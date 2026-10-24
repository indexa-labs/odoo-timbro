# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.addons.payment import utils as payment_utils


class PaymentProvider(models.Model):
    _inherit = "payment.provider"

    code = fields.Selection(selection_add=[("timbro", "Timbro Checkout")], ondelete={"timbro": "set default"})
    timbro_setup_heading = fields.Char(related="company_id.timbro_setup_heading")
    timbro_setup_state = fields.Selection(related="company_id.timbro_setup_state")
    timbro_payments_status = fields.Selection(related="company_id.timbro_integration_id.payments_status")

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

    @api.model
    def _find_available_providers(self, *args, report=None, **kwargs):
        """Hide Timbro Checkout from payers while Timbro does not let its company collect."""
        providers = super()._find_available_providers(*args, report=report, **kwargs)
        unfiltered_providers = providers
        providers = providers.filtered(
            lambda provider: provider.code != "timbro" or provider.company_id._timbro_collects_payments()
        )
        payment_utils.add_to_report(
            report,
            unfiltered_providers - providers,
            available=False,
            reason=self.env._("Timbro does not let this company collect payments yet"),
        )
        return providers

    def action_start_onboarding(self, menu_id=None):
        """Connect the company to Timbro, or, once it is connected, publish Timbro Checkout and open it."""
        if self.code != "timbro":
            return super().action_start_onboarding(menu_id=menu_id)
        self.ensure_one()
        if self.company_id._timbro_connection_blocker():
            return self.company_id.action_timbro_connect()
        self._timbro_publish()
        return {
            "type": "ir.actions.act_window",
            "res_model": "payment.provider",
            "res_id": self.id,
            "views": [[False, "form"]],
        }

    def _timbro_publish(self):
        """Offer Checkout to payers; whether Timbro lets the company collect still decides if they see it."""
        self.filtered(lambda provider: provider.code == "timbro").is_published = True

    def _timbro_sync_mode(self):
        """Checkout charges in the mode of the company's Timbro integration; the provider shows the same mode."""
        for provider in self.filtered(lambda provider: provider.code == "timbro"):
            provider.is_live = provider.company_id._timbro_integration().mode == "live"

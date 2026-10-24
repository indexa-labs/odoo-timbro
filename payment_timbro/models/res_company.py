# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging

from odoo import api, fields, models
from odoo.addons.timbro.models import client as timbro_client
from odoo.exceptions import UserError
from odoo.modules import Manifest
from timbro_payments import TimbroError, TimbroPayments

_logger = logging.getLogger(__name__)
APPLICATION = f"odoo-payment_timbro/{Manifest.for_addon('payment_timbro').version}"
PAYMENT_EVENTS = ["payment.succeeded", "payment.declined", "payment.canceled", "payment.expired"]
REFUND_EVENTS = ["refund.succeeded", "refund.declined", "refund.operator_required"]


def payments_client(credential, origin, *, http_client=None):
    """Return a Payments client for one unit of work, on the shared connection pool; use it as a context manager."""
    return TimbroPayments(
        credential=credential,
        base_url=origin,
        max_retries=1,
        http_client=http_client or timbro_client.shared_http_client(),
        application=APPLICATION,
    )


class ResCompany(models.Model):
    _inherit = "res.company"

    onboarding_payment_module = fields.Selection(selection_add=[("timbro", "Timbro Checkout")])

    @api.depends("currency_id", "country_id", "account_fiscal_country_id")
    def _compute_onboarding_payment_module(self):
        result = super()._compute_onboarding_payment_module()
        for company in self:
            if company._timbro_setup_state_value() != "unsupported":
                company.onboarding_payment_module = "timbro"
        return result

    def _timbro_collects_payments(self):
        """Whether Timbro lets this company collect payments now, in its integration's mode."""
        self.ensure_one()
        integration = self._timbro_integration()
        return bool(integration) and not integration._blocker() and integration.payments_status == "active"

    def _timbro_connect(self, client_id, private_key, key_id):
        result = super()._timbro_connect(client_id, private_key, key_id)
        self._timbro_checkout_providers()._timbro_publish()
        return result

    def _timbro_checkout_providers(self):
        return self.env["payment.provider"].sudo().search([("code", "=", "timbro"), ("company_id", "in", self.ids)])

    def _timbro_payments_client(self):
        """A Payments client on the company's Timbro integration; use it as a context manager."""
        self.ensure_one()
        blocker = self._timbro_connection_blocker()
        if blocker:
            raise UserError(blocker)
        return payments_client(self._timbro_integration()._credential(), timbro_client.api_origin())

    def _timbro_connected(self):
        result = super()._timbro_connected()
        self._timbro_checkout_providers()._timbro_sync_mode()
        return result

    def _timbro_webhook_events(self):
        return [*super()._timbro_webhook_events(), *PAYMENT_EVENTS, *REFUND_EVENTS]

    def _timbro_handle_webhook_event(self, event):
        result = super()._timbro_handle_webhook_event(event)
        if event["type"].startswith(("payment.", "refund.")):
            refund = event["type"].startswith("refund.")
            try:
                with self._timbro_payments_client() as client:
                    data = (client.refunds if refund else client.payments).retrieve(event["data"]["id"])
            except (TimbroError, UserError) as error:
                _logger.warning("Timbro Checkout %s not read for its webhook: %s", event["data"]["id"], error)
                return result
            self._timbro_checkout_updated(data, refund=refund)
        return result

    def _timbro_checkout_updated(self, data, *, refund):
        """Act on Checkout's current Payment or Refund, read for a webhook; add-ons that collect extend it."""
        tx = self.env["payment.transaction"].search(
            [
                ("provider_code", "=", "timbro"),
                ("company_id", "=", self.id),
                ("reference", "=", data["refundReference" if refund else "paymentReference"]),
            ]
        )
        if tx:
            tx._record(data)

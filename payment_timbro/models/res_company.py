# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import ast
import logging
from pathlib import Path

from odoo import models
from odoo.addons.timbro.models.client import base_url, credential_arguments
from odoo.exceptions import UserError
from timbro_payments import TimbroError, TimbroPayments

_logger = logging.getLogger(__name__)
APPLICATION = "odoo-payment_timbro/{}".format(
    ast.literal_eval((Path(__file__).parents[1] / "__manifest__.py").read_text())["version"]
)
PAYMENT_EVENTS = ["payment.succeeded", "payment.declined", "payment.canceled", "payment.expired"]
REFUND_EVENTS = ["refund.succeeded", "refund.declined", "refund.operator_required"]


def payments_client(credential, origin, *, http_client=None):
    """Return a Payments client for one unit of work; use it as a context manager. `None` keeps the SDK origin."""
    return TimbroPayments(
        **credential_arguments(credential),
        **({"base_url": origin} if origin else {}),
        timeout=10,
        max_retries=1,
        http_client=http_client,
        application=APPLICATION,
    )


class ResCompany(models.Model):
    _inherit = "res.company"

    def _timbro_payments_client(self):
        """A Payments client on the company's Timbro credential; use it as a context manager."""
        self.ensure_one()
        blocker = self._timbro_connection_blocker()
        if blocker:
            raise UserError(blocker)
        return payments_client(self._timbro_integration()._credential(), base_url())

    def _timbro_connected(self):
        result = super()._timbro_connected()
        self.env["payment.provider"].sudo().search([("company_id", "=", self.id)])._timbro_sync_mode()
        return result

    def _timbro_key_capabilities(self):
        return [*super()._timbro_key_capabilities(), self.env._("Payments")]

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
            tx = self.env["payment.transaction"].search(
                [
                    ("provider_code", "=", "timbro"),
                    ("company_id", "=", self.id),
                    ("reference", "=", data["refundReference" if refund else "paymentReference"]),
                ]
            )
            if tx:
                tx._record(data)
        return result

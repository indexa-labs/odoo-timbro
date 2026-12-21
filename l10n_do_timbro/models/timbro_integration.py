# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging

from odoo import fields, models
from timbro_sdk import TimbroError

from .client import APPLICATION
from .setup_progress import setup_progress

_logger = logging.getLogger(__name__)


class TimbroIntegration(models.Model):
    _inherit = "timbro.integration"

    invoices_unready_document_codes = fields.Char(
        string="Document types not ready",
        readonly=True,
        copy=False,
        help="e-CF types Timbro cannot issue yet in this mode, such as 34,45; empty when every type is ready.",
    )
    # A key, not the message: the readiness cron writes it without the owner's language.
    invoices_pending_reason = fields.Selection(
        [
            ("merchant_setup", "You still need to finish setting up your business in Timbro"),
            ("review", "Timbro or the DGII are reviewing your setup"),
            ("inactive", "Electronic invoices are not active in Timbro yet"),
        ],
        string="Pending in Timbro",
        readonly=True,
        copy=False,
    )

    def _apply_business(self, business):
        """Store what Checkout reports about electronic invoicing in this mode: what remains to activate it."""
        result = super()._apply_business(business)
        capabilities = business["capabilities"]
        pending = [
            requirement
            for requirement in business["requirements"]
            if "invoices" in requirement["blocks"] and requirement.get("mode", self.mode) == self.mode
        ]
        # Each e-CF type's numbering and certificate readiness; Timbro omits it when it cannot tell.
        document_types = ((business.get("invoicing") or {}).get(self.mode) or {}).get("documentTypes") or []
        unready = sorted(entry["type"].removeprefix("E") for entry in document_types if entry["status"] != "ready")
        reason = False
        if capabilities["invoices"][self.mode]["status"] != "active":
            if any(requirement["owner"] == "merchant" for requirement in pending):
                reason = "merchant_setup"
            elif pending:
                reason = "review"
            else:
                reason = "inactive"
        self.sudo().write(
            {
                "invoices_unready_document_codes": ",".join(unready) or False,
                "invoices_pending_reason": reason,
                "invoices_setup_progress": setup_progress(business, self.mode),
            }
        )
        return result

    def _invoices_pending_message(self):
        """What keeps electronic invoicing inactive, in the reader's language, or False."""
        labels = dict(self._fields["invoices_pending_reason"]._description_selection(self.env))
        return labels.get(self.invoices_pending_reason, False)

    def _refresh_readiness(self, *, raise_on_error=False):
        refreshed = super()._refresh_readiness(raise_on_error=raise_on_error)
        if refreshed:
            try:
                self._refresh_test_invoice(self.company_id._timbro_client(application=APPLICATION))
            except TimbroError as error:
                _logger.info("Timbro test invoice refresh skipped for company %s: %s", self.company_id.id, error.code)
        return refreshed

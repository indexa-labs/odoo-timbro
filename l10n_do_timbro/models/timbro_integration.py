# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging

from odoo import api, fields, models
from timbro_invoices import TimbroError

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
    invoices_status_message = fields.Text(string="Pending in Timbro", readonly=True, copy=False)
    can_record_sequences = fields.Boolean(compute="_compute_can_record_sequences")

    @api.depends("mode")
    def _compute_can_record_sequences(self):
        # Live mode for an integration is approved with `sequences:live`, the scope that records sequences.
        for integration in self:
            integration.can_record_sequences = integration.mode == "live"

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
        message = False
        if capabilities["invoices"][self.mode]["status"] != "active":
            if any(requirement["owner"] == "merchant" for requirement in pending):
                message = self.env._("You still need to finish your company setup in Timbro")
            elif pending:
                message = self.env._("Timbro or the DGII are reviewing your setup")
            else:
                message = self.env._("Electronic invoices are not active in Timbro yet")
        self.sudo().write(
            {
                "invoices_unready_document_codes": ",".join(unready) or False,
                "invoices_status_message": message,
                "invoices_setup_progress": setup_progress(business, self.mode),
            }
        )
        details = business.get("fiscalDetails") or {}
        self.company_id.sudo()._l10n_do_fill_from_business(
            legal_name=business.get("legalName"),
            address=details.get("address"),
            city=(details.get("location") or {}).get("name"),
            phone=details.get("phone"),
            email=details.get("email"),
            income_type=details.get("defaultIncomeType"),
        )
        return result

    def _refresh_readiness(self, *, raise_on_error=False):
        refreshed = super()._refresh_readiness(raise_on_error=raise_on_error)
        if refreshed:
            try:
                self._refresh_test_invoice(self.company_id._timbro_invoices_client())
            except TimbroError as error:
                _logger.info("Timbro test invoice refresh skipped for company %s: %s", self.company_id.id, error.code)
        return refreshed

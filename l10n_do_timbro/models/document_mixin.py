# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging
import uuid

from odoo import api, fields, models
from odoo.addons.timbro.models.client import error_text
from odoo.exceptions import AccessError, UserError
from timbro_invoices import TimbroError

_logger = logging.getLogger(__name__)


class TimbroDocumentMixin(models.AbstractModel):
    _name = "l10n_do_timbro.document_mixin"
    _description = "Timbro fiscal status and artifacts"

    _timbro_additional_projected_fields = frozenset()

    _timbro_projected_fields = frozenset(
        {
            "timbro_invoice_id",
            "timbro_invoice_status",
            "timbro_fiscal_number",
            "timbro_accepted_at",
            "timbro_security_code",
            "timbro_signed_at",
            "timbro_verification_url",
            "timbro_delivery_id",
            "timbro_delivery_state",
            "timbro_delivery_email",
            "timbro_xml_status",
            "timbro_xml_sha256",
            "timbro_pdf_status",
            "timbro_pdf_sha256",
            "timbro_files_status",
            "timbro_last_error_code",
            "timbro_last_error_message",
            "timbro_last_attempt_at",
        }
    )

    timbro_invoice_id = fields.Char(readonly=True, copy=False, index=True)
    timbro_invoice_status = fields.Selection(
        [
            ("not_queued", "Not sent"),
            ("queued", "Waiting to send"),
            ("processing", "Processing"),
            ("accepted", "Accepted"),
            ("accepted_with_findings", "Conditionally accepted"),
            ("rejected", "Rejected by Timbro"),
            ("authority_rejected", "Rejected by DGII"),
            ("outcome_unknown", "Awaiting DGII confirmation"),
            ("intervention_required", "Action required"),
            ("closed", "Closed in Timbro"),
            ("blocked", "Blocked"),
            ("imported", "Issued before Timbro"),
        ],
        string="e-CF Status",
        default="not_queued",
        readonly=True,
        copy=False,
    )
    timbro_fiscal_number = fields.Char(string="e-NCF", readonly=True, copy=False, index=True)
    timbro_accepted_at = fields.Datetime(string="Accepted On", readonly=True, copy=False)
    # The DGII requires these on every printed e-CF; Timbro returns them once the document is signed.
    timbro_security_code = fields.Char(string="Security Code", readonly=True, copy=False)
    timbro_signed_at = fields.Datetime(string="Digital Signature Date", readonly=True, copy=False)
    timbro_verification_url = fields.Char(string="DGII Verification Link", readonly=True, copy=False)
    timbro_delivery_id = fields.Char(readonly=True, copy=False)
    timbro_delivery_state = fields.Selection(
        [
            ("pending", "Pending"),
            ("submitted", "Sent"),
            ("delivered", "Delivered"),
            ("bounced", "Bounced"),
            ("failed", "Failed"),
            ("suppressed", "Not emailed"),
        ],
        string="e-CF Email",
        readonly=True,
        copy=False,
    )
    timbro_delivery_email = fields.Char(string="e-CF Emailed To", readonly=True, copy=False)
    timbro_xml_status = fields.Selection(
        [
            ("not_ready", "Not ready"),
            ("not_applicable", "Not applicable"),
            ("pending", "Pending"),
            ("ready", "Ready"),
            ("unavailable", "Unavailable"),
        ],
        string="Signed XML Status",
        default="not_ready",
        readonly=True,
        copy=False,
    )
    timbro_xml_sha256 = fields.Char(string="Signed XML SHA-256", readonly=True, copy=False)
    timbro_pdf_status = fields.Selection(
        [
            ("not_ready", "Not ready"),
            ("not_applicable", "Not applicable"),
            ("pending", "Pending"),
            ("ready", "Ready"),
            ("unavailable", "Unavailable"),
        ],
        string="PDF Status",
        default="not_ready",
        readonly=True,
        copy=False,
    )
    timbro_pdf_sha256 = fields.Char(string="PDF SHA-256", readonly=True, copy=False)
    timbro_files_status = fields.Selection(
        [
            ("not_ready", "Not ready"),
            ("pending", "Pending storage"),
            ("partial", "Partially stored"),
            ("ready", "Stored"),
            ("action_required", "Action required"),
        ],
        string="Fiscal Files Status",
        default="not_ready",
        readonly=True,
        copy=False,
    )
    timbro_last_error_code = fields.Char(string="Last Error Code", readonly=True, copy=False)
    timbro_last_error_message = fields.Text(string="Last Error", readonly=True, copy=False)
    timbro_last_attempt_at = fields.Datetime(string="Last Attempt", readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        protected = self._timbro_projected_fields | self._timbro_additional_projected_fields
        defaults = self.default_get(list(protected))
        if any(self.env.context.get(f"default_{name}") for name in protected) or any(
            (vals[name] or False) != (defaults.get(name) or False)
            for vals in vals_list
            for name in protected.intersection(vals)
        ):
            if not (self.env.su and self.env.context.get("l10n_do_timbro_internal_projection")):
                raise AccessError(self.env._("Only the Timbro connection can update these fiscal details."))
        return super().create(vals_list)

    def write(self, vals):
        if (self._timbro_projected_fields | self._timbro_additional_projected_fields).intersection(vals):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_projection"):
                raise AccessError(self.env._("Only the Timbro connection can update these fiscal details."))
        return super().write(vals)

    def action_timbro_open_verification(self):
        self.ensure_one()
        return {"type": "ir.actions.act_url", "url": self.timbro_verification_url, "target": "new"}

    def _timbro_accepted(self):
        """Run once when Timbro accepts this document's e-CF."""

    def _timbro_write_delivery(self, delivery):
        self.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_delivery_id": delivery["id"],
                "timbro_delivery_state": delivery["state"],
                "timbro_delivery_email": delivery["recipientEmail"],
            }
        )

    def _timbro_deliver(self, email):
        """Ask Timbro to email this accepted e-CF, with its PDF and signed XML, to `email`."""
        self.ensure_one()
        try:
            delivery = self.company_id._timbro_invoices_client().invoices.deliver(
                self.timbro_invoice_id,
                {"recipientEmail": email, "attachments": {"pdf": True, "xml": True}},
                # One key per request to send; the SDK reuses it on its own retries.
                idempotency_key=f"odoo:{self._name}:{self.id}:delivery:{uuid.uuid4()}",
            )
        except TimbroError as error:
            raise UserError(error_text(error, self.env)) from error
        self._timbro_write_delivery(delivery)

    def _timbro_refresh_delivery(self, delivery_id):
        """Record the latest outcome of this e-CF's email, as Timbro reports it."""
        self.ensure_one()
        if delivery_id != self.timbro_delivery_id:
            return
        try:
            delivery = self.company_id._timbro_invoices_client().invoices.retrieve_delivery(
                self.timbro_invoice_id, delivery_id
            )
        except TimbroError as error:
            _logger.warning("Timbro delivery %s not read: %s", delivery_id, error)
            return
        self._timbro_write_delivery(delivery)

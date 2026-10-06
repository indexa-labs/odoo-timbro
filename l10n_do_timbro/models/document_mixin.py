# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import AccessError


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

    timbro_invoice_id = fields.Char(string="Timbro invoice", readonly=True, copy=False, index=True)
    timbro_invoice_status = fields.Selection(
        [
            ("not_queued", "Not queued"),
            ("queued", "Queued"),
            ("processing", "Processing"),
            ("accepted", "Accepted"),
            ("accepted_with_findings", "Accepted with findings"),
            ("rejected", "Rejected"),
            ("authority_rejected", "Rejected by DGII"),
            ("outcome_unknown", "Outcome unknown"),
            ("intervention_required", "Action required"),
            ("blocked", "Blocked"),
        ],
        string="Timbro status",
        default="not_queued",
        readonly=True,
        copy=False,
    )
    timbro_fiscal_number = fields.Char(string="e-NCF", readonly=True, copy=False, index=True)
    timbro_accepted_at = fields.Char(string="Accepted at Timbro", readonly=True, copy=False)
    # The DGII requires these on every printed e-CF; Timbro returns them once the document is signed.
    timbro_security_code = fields.Char(string="Security code", readonly=True, copy=False)
    timbro_signed_at = fields.Char(string="Digital signature date", readonly=True, copy=False)
    timbro_verification_url = fields.Char(string="DGII verification link", readonly=True, copy=False)
    timbro_xml_status = fields.Selection(
        [
            ("not_ready", "Not ready"),
            ("not_applicable", "Not applicable"),
            ("pending", "Pending"),
            ("ready", "Ready"),
            ("unavailable", "Unavailable"),
        ],
        string="Signed XML status",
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
        string="PDF status",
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
        string="Fiscal artifact archive status",
        default="not_ready",
        readonly=True,
        copy=False,
    )
    timbro_last_error_code = fields.Char(string="Last error code", readonly=True, copy=False)
    timbro_last_error_message = fields.Text(string="Last error", readonly=True, copy=False)
    timbro_last_attempt_at = fields.Datetime(string="Last attempt", readonly=True, copy=False)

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

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import AccessError


class FiscalProjection(models.AbstractModel):
    _name = "l10n_do_timbro.fiscal_projection"
    _description = "Timbro fiscal status and artifacts"

    _timbro_additional_projected_fields = frozenset()

    _timbro_projected_fields = frozenset(
        {
            "timbro_operation_id",
            "timbro_operation_status",
            "timbro_fiscal_number",
            "timbro_accepted_at",
            "timbro_signed_document_status",
            "timbro_signed_document_sha256",
            "timbro_signed_document_artifact_id",
            "timbro_printed_representation_status",
            "timbro_printed_representation_sha256",
            "timbro_printed_representation_artifact_id",
            "timbro_printed_representation_profile",
            "timbro_printed_representation_profile_version",
            "timbro_printed_representation_result_code",
            "timbro_printed_representation_size",
            "timbro_printed_representation_page_count",
            "timbro_artifact_archive_status",
            "timbro_last_error_code",
            "timbro_last_error_message",
            "timbro_last_attempt_at",
        }
    )

    timbro_operation_id = fields.Char(string="Timbro operation", readonly=True, copy=False, index=True)
    timbro_operation_status = fields.Selection(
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
    timbro_signed_document_status = fields.Selection(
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
    timbro_signed_document_sha256 = fields.Char(string="Signed XML SHA-256", readonly=True, copy=False)
    timbro_signed_document_artifact_id = fields.Char(string="Signed XML artifact ID", readonly=True, copy=False)
    timbro_printed_representation_status = fields.Selection(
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
    timbro_printed_representation_sha256 = fields.Char(string="PDF SHA-256", readonly=True, copy=False)
    timbro_printed_representation_artifact_id = fields.Char(string="PDF artifact ID", readonly=True, copy=False)
    timbro_printed_representation_profile = fields.Char(string="PDF profile", readonly=True, copy=False)
    timbro_printed_representation_profile_version = fields.Char(string="PDF profile version", readonly=True, copy=False)
    timbro_printed_representation_result_code = fields.Char(string="PDF result code", readonly=True, copy=False)
    timbro_printed_representation_size = fields.Integer(string="PDF size", readonly=True, copy=False)
    timbro_printed_representation_page_count = fields.Integer(string="PDF page count", readonly=True, copy=False)
    timbro_artifact_archive_status = fields.Selection(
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
    timbro_artifact_attachment_count = fields.Integer(
        string="Fiscal artifacts",
        compute="_compute_timbro_artifact_attachment_count",
        compute_sudo=True,
    )

    @api.model
    def _timbro_projection_module_names(self):
        return ("l10n_do_timbro",)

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
            self.env["ir.module.module"]._timbro_lock_installed_modules(*self._timbro_projection_module_names())
        return super().create(vals_list)

    def write(self, vals):
        if (self._timbro_projected_fields | self._timbro_additional_projected_fields).intersection(vals):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_projection"):
                raise AccessError(self.env._("Only the Timbro connection can update these fiscal details."))
            self.env["ir.module.module"]._timbro_lock_installed_modules(*self._timbro_projection_module_names())
        return super().write(vals)

    @api.depends("timbro_operation_id")
    def _compute_timbro_artifact_attachment_count(self):
        counts = (
            dict(
                self.env["ir.attachment"]._read_group(
                    [
                        ("res_model", "=", self._name),
                        ("res_id", "in", self.ids),
                        ("company_id", "in", self.company_id.ids),
                        ("timbro_artifact_id", "!=", False),
                    ],
                    ["res_id"],
                    ["__count"],
                )
            )
            if self
            else {}
        )
        for origin in self:
            origin.timbro_artifact_attachment_count = counts.get(origin.id, 0)

    def action_timbro_artifacts(self):
        self.ensure_one()
        self.check_access("read")
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Fiscal artifacts"),
            "res_model": "ir.attachment",
            "view_mode": "list,form",
            "domain": [
                ("res_model", "=", self._name),
                ("res_id", "=", self.id),
                ("company_id", "=", self.company_id.id),
                ("timbro_artifact_id", "!=", False),
            ],
            "context": {"default_res_model": self._name, "default_res_id": self.id},
        }

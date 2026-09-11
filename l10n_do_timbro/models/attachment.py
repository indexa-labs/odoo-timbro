# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError


class IrAttachment(models.Model):
    _inherit = "ir.attachment"

    timbro_artifact_id = fields.Char(
        string="ID del artefacto Timbro", index=True, copy=False, readonly=True,
    )
    timbro_artifact_kind = fields.Selection(
        [
            ("signed_complete_document", "Documento completo firmado"),
            ("printed_representation", "Representación impresa"),
            ("received_signed_document", "Documento firmado recibido"),
        ],
        string="Tipo de artefacto Timbro", index=True, copy=False, readonly=True,
    )
    timbro_artifact_sha256 = fields.Char(
        string="SHA-256 del artefacto Timbro", index=True, copy=False, readonly=True,
    )
    timbro_operation_id = fields.Char(
        string="Operación Timbro", index=True, copy=False, readonly=True,
    )

    _timbro_artifact_identity_company_unique = models.Constraint(
        "unique(company_id, timbro_artifact_id)",
        "A Timbro artifact identity can only be archived once per company.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        timbro_values = {
            "timbro_artifact_id", "timbro_artifact_kind", "timbro_artifact_sha256", "timbro_operation_id",
        }
        if any(timbro_values.intersection(vals) for vals in vals_list):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_artifact"):
                raise AccessError(_("Timbro fiscal artifacts are created only by the connector."))
        return super().create(vals_list)

    def write(self, vals):
        timbro_values = {
            "timbro_artifact_id", "timbro_artifact_kind", "timbro_artifact_sha256", "timbro_operation_id",
        }
        if timbro_values.intersection(vals):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_artifact"):
                raise AccessError(_("Timbro fiscal artifact provenance is writable only by the connector."))
        if any(record.timbro_artifact_id for record in self):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_artifact"):
                raise AccessError(_("Archived Timbro fiscal artifacts are immutable."))
        return super().write(vals)

    def unlink(self):
        if any(record.timbro_artifact_id for record in self):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_artifact"):
                raise AccessError(_("Archived Timbro fiscal artifacts cannot be deleted."))
        return super().unlink()

    @api.model
    def _timbro_safe_artifact_name(self, artifact_id, kind, media_type):
        """Keep a deterministic, filesystem-safe name while retaining identity in fields."""
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", artifact_id).strip("._") or "artifact"
        extension = "pdf" if media_type == "application/pdf" else "xml"
        return f"Timbro {kind} {safe_id}.{extension}"

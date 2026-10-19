# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import re

from odoo import api, fields, models
from odoo.exceptions import AccessError


class IrAttachment(models.Model):
    _inherit = "ir.attachment"

    timbro_invoice_id = fields.Char(
        string="Timbro invoice ID",
        copy=False,
        readonly=True,
    )
    timbro_file_kind = fields.Selection(
        [
            ("xml", "Signed XML"),
            ("pdf", "PDF"),
        ],
        string="Fiscal file type",
        copy=False,
        readonly=True,
    )
    timbro_file_sha256 = fields.Char(
        string="Fiscal file SHA-256 hash",
        copy=False,
        readonly=True,
    )

    _timbro_invoice_file_identity_unique = models.UniqueIndex(
        "(company_id, timbro_invoice_id, timbro_file_kind) WHERE timbro_invoice_id IS NOT NULL",
        "This invoice file is already saved in this company.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        timbro_values = {
            "timbro_invoice_id",
            "timbro_file_kind",
            "timbro_file_sha256",
        }
        if any(self.env.context.get(f"default_{name}") for name in timbro_values) or any(
            timbro_values.intersection(vals) for vals in vals_list
        ):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_artifact"):
                raise AccessError(self.env._("Only the Timbro connection can save fiscal files."))
        return super().create(vals_list)

    def write(self, vals):
        timbro_values = {
            "timbro_invoice_id",
            "timbro_file_kind",
            "timbro_file_sha256",
        }
        if timbro_values.intersection(vals):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_artifact"):
                raise AccessError(self.env._("Only the Timbro connection can update fiscal file data."))
        # The mail preview stores a first-page thumbnail on PDF attachments; it never touches the artifact bytes.
        if any(record.timbro_invoice_id for record in self) and not vals.keys() <= {"thumbnail"}:
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_artifact"):
                raise AccessError(self.env._("A saved fiscal file cannot be changed."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_retained_fiscal_artifact(self):
        if any(record.timbro_invoice_id for record in self):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_artifact"):
                raise AccessError(self.env._("A saved fiscal file cannot be deleted."))

    @api.model
    def _timbro_fiscal_file_name(self, origin, invoice_id, kind):
        """Name an archived file after the native document (its e-NCF); identity stays in the Timbro fields."""
        base = origin.timbro_fiscal_number or (origin.name if origin.name != "/" else "") or ""
        base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
        if not base:
            base = "Timbro_" + (re.sub(r"[^A-Za-z0-9._-]+", "_", invoice_id).strip("._") or "invoice")
        return f"{base}.{kind}"

    @api.model
    def _timbro_archived_file(self, move, kind, invoice_id, sha256):
        """The file of one kind archived on the move for this issuance and digest, or an empty recordset."""
        return self.search(
            [
                ("company_id", "=", move.company_id.id),
                ("res_model", "=", move._name),
                ("res_id", "=", move.id),
                ("timbro_invoice_id", "=", invoice_id),
                ("timbro_file_kind", "=", kind),
                ("timbro_file_sha256", "=", sha256),
            ],
            limit=1,
        )

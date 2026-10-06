# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import re

from odoo import api, fields, models
from odoo.exceptions import AccessError


class IrAttachment(models.Model):
    _inherit = "ir.attachment"

    timbro_invoice_id = fields.Char(
        string="Identificador de la factura Timbro",
        index=True,
        copy=False,
        readonly=True,
    )
    timbro_file_kind = fields.Selection(
        [
            ("xml", "XML firmado"),
            ("pdf", "PDF"),
        ],
        string="Tipo de archivo fiscal",
        index=True,
        copy=False,
        readonly=True,
    )
    timbro_file_sha256 = fields.Char(
        string="Huella SHA-256 del archivo fiscal",
        index=True,
        copy=False,
        readonly=True,
    )

    _timbro_invoice_file_identity_unique = models.Constraint(
        "unique(company_id, timbro_invoice_id, timbro_file_kind)",
        "Este archivo de la factura ya está guardado en este negocio.",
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
                raise AccessError(self.env._("Los archivos fiscales los guarda solo la conexión con Timbro."))
            self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro")
        return super().create(vals_list)

    def write(self, vals):
        timbro_values = {
            "timbro_invoice_id",
            "timbro_file_kind",
            "timbro_file_sha256",
        }
        if timbro_values.intersection(vals):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_artifact"):
                raise AccessError(self.env._("Los datos del archivo fiscal los actualiza solo la conexión con Timbro."))
            self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro")
        # The mail preview stores a first-page thumbnail on PDF attachments; it never touches the artifact bytes.
        if any(record.timbro_invoice_id for record in self) and not vals.keys() <= {"thumbnail"}:
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_artifact"):
                raise AccessError(self.env._("Un archivo fiscal guardado no se puede cambiar."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_retained_fiscal_artifact(self):
        if any(record.timbro_invoice_id for record in self):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_artifact"):
                raise AccessError(self.env._("Un archivo fiscal guardado no se puede borrar."))

    @api.model
    def _timbro_safe_invoice_file_name(self, invoice_id, kind):
        """Keep a deterministic, filesystem-safe name while retaining identity in fields."""
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", invoice_id).strip("._") or "invoice"
        return f"Timbro {safe_id}.{kind}"

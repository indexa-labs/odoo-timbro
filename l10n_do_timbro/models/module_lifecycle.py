# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models
from odoo.exceptions import AccessDenied
from odoo.fields import Domain

_MOVE_HISTORY_FIELDS = (
    "timbro_source_id",
    "timbro_invoice_id",
    "timbro_fiscal_number",
    "timbro_accepted_at",
    "timbro_xml_sha256",
    "timbro_pdf_sha256",
)
_MOVE_HISTORY_STATES = (
    ("timbro_invoice_status", "not_queued"),
    ("timbro_xml_status", "not_ready"),
    ("timbro_pdf_status", "not_ready"),
    ("timbro_files_status", "not_ready"),
)
_ATTACHMENT_HISTORY_FIELDS = ("timbro_invoice_id", "timbro_file_sha256")


class TimbroModuleLifecycle(models.Model):
    _inherit = "ir.module.module"

    def _timbro_assert_no_base_retained_history(self):
        if not self.env.is_system():
            raise AccessDenied()
        # The scans must see every company's history, whatever the administrator's companies and access rights.
        if self.sudo()._timbro_has_retained_history():
            self._l10n_do_fiscal_raise_retention_error()

    def _timbro_has_retained_history(self):
        return (
            bool(self.env["l10n_do_timbro.outbox"].search_count([], limit=1))
            or self._timbro_model_has_fields("account.move", _MOVE_HISTORY_FIELDS, _MOVE_HISTORY_STATES)
            or self._timbro_model_has_fields("ir.attachment", _ATTACHMENT_HISTORY_FIELDS)
        )

    def _timbro_model_has_fields(self, model_name, field_names, nondefault_fields=()):
        terms = [Domain(field_name, "!=", False) for field_name in field_names]
        terms.extend(Domain(field_name, "!=", default) for field_name, default in nondefault_fields)
        return bool(self.env[model_name].search_count(Domain.OR(terms), limit=1))

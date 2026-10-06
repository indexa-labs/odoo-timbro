# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models
from odoo.exceptions import AccessDenied, UserError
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
        current_env = self.sudo().env
        if self._timbro_has_base_retained_history(current_env):
            self._timbro_raise_history_retention_error(self.env)

    @classmethod
    def _timbro_has_base_retained_history(cls, env):
        has_history = any(cls._timbro_model_has_rows(env, model_name) for model_name in ("l10n_do_timbro.outbox",))
        has_history = has_history or cls._timbro_model_has_fields(
            env,
            "account.move",
            _MOVE_HISTORY_FIELDS,
            _MOVE_HISTORY_STATES,
        )
        return has_history or cls._timbro_model_has_fields(env, "ir.attachment", _ATTACHMENT_HISTORY_FIELDS)

    @staticmethod
    def _timbro_raise_history_retention_error(env):
        raise UserError(env._("Modules with retained fiscal or payment history cannot be uninstalled."))

    @staticmethod
    def _timbro_model_has_rows(env, model_name):
        return bool(env[model_name].sudo().search_count([], limit=1))

    @staticmethod
    def _timbro_model_has_fields(env, model_name, field_names, nondefault_fields=()):
        terms = [Domain(field_name, "!=", False) for field_name in field_names]
        terms.extend(Domain(field_name, "!=", default) for field_name, default in nondefault_fields)
        domain = Domain.OR(terms)
        return bool(env[model_name].sudo().search_count(domain, limit=1))

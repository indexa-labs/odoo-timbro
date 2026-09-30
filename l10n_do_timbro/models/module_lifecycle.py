# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.addons.base.models.ir_module import assert_log_admin_access
from odoo.exceptions import AccessDenied, UserError
from odoo.fields import Domain
from odoo.tools import SQL
from psycopg2.errors import LockNotAvailable

_BASE_HISTORY_MODELS = (
    "account.move",
    "ir.attachment",
    "l10n_do_timbro.outbox",
    "l10n_do_timbro.received_document",
    "l10n_do_timbro.received_document_line",
    "l10n_do_timbro.received_response_outbox",
)
_MOVE_HISTORY_FIELDS = (
    "timbro_source_id",
    "timbro_prepared_source_identity",
    "timbro_operation_id",
    "timbro_fiscal_number",
    "timbro_accepted_at",
    "timbro_signed_document_sha256",
    "timbro_signed_document_artifact_id",
    "timbro_printed_representation_sha256",
    "timbro_printed_representation_artifact_id",
    "timbro_received_document_id",
    "timbro_external_fiscal_number",
)
_MOVE_HISTORY_STATES = (
    ("timbro_operation_status", "not_queued"),
    ("timbro_signed_document_status", "not_ready"),
    ("timbro_printed_representation_status", "not_ready"),
    ("timbro_artifact_archive_status", "not_ready"),
)
_ATTACHMENT_HISTORY_FIELDS = (
    "timbro_artifact_id",
    "timbro_artifact_sha256",
    "timbro_operation_id",
)


class TimbroModuleLifecycle(models.Model):
    _inherit = "ir.module.module"

    @assert_log_admin_access
    def button_uninstall(self):
        if not self.env.is_system():
            raise AccessDenied()
        modules_to_remove = self | self.downstream_dependencies()
        self._timbro_preflight_module_removal(set(modules_to_remove.mapped("name")))
        return super().button_uninstall()

    def _timbro_preflight_module_removal(self, module_names):
        if "l10n_do_timbro" in module_names:
            self._timbro_assert_no_base_retained_history()

    def _timbro_assert_no_base_retained_history(self, *, protect_writers=False):
        if not self.env.is_system():
            raise AccessDenied()
        if protect_writers:
            self._timbro_lock_history_tables(_BASE_HISTORY_MODELS)

        current_env = self.sudo().env
        if self._timbro_has_base_retained_history(current_env):
            self._timbro_raise_history_retention_error(self.env)
        with self.env.registry.cursor(readonly=False) as cr:
            fresh_env = api.Environment(cr, api.SUPERUSER_ID, self.env.context)
            if self._timbro_has_base_retained_history(fresh_env):
                self._timbro_raise_history_retention_error(self.env)

    @classmethod
    def _timbro_has_base_retained_history(cls, env):
        has_history = any(
            cls._timbro_model_has_rows(env, model_name)
            for model_name in (
                "l10n_do_timbro.outbox",
                "l10n_do_timbro.received_document",
                "l10n_do_timbro.received_document_line",
                "l10n_do_timbro.received_response_outbox",
            )
        )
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

    def _timbro_lock_history_tables(self, model_names):
        self.env.flush_all()
        tables = sorted({self.env[model_name]._table for model_name in model_names})
        try:
            with self.env.cr.savepoint():
                self.env.cr.execute("SHOW lock_timeout")
                previous_timeout = self.env.cr.fetchone()[0]
                self.env.cr.execute("SELECT set_config('lock_timeout', %s, true)", ("5s",))
                for table in tables:
                    self.env.cr.execute(SQL("LOCK TABLE %s IN SHARE MODE", SQL.identifier(table)))
                self.env.cr.execute(
                    "SELECT set_config('lock_timeout', %s, true)",
                    (previous_timeout,),
                )
        except LockNotAvailable as error:
            raise UserError(
                self.env._("Fiscal or payment history is being updated. Retry module removal shortly.")
            ) from error

    @staticmethod
    def _timbro_model_has_rows(env, model_name):
        return bool(env[model_name].sudo().search_count([], limit=1))

    @staticmethod
    def _timbro_model_has_fields(env, model_name, field_names, nondefault_fields=()):
        terms = [Domain(field_name, "!=", False) for field_name in field_names]
        terms.extend(Domain(field_name, "!=", default) for field_name, default in nondefault_fields)
        domain = Domain.OR(terms)
        return bool(env[model_name].sudo().search_count(domain, limit=1))

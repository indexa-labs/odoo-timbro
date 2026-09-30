# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.exceptions import AccessDenied

_POS_HISTORY_MODELS = (
    "account.move",
    "l10n_do_timbro.outbox",
    "pos.order",
    "pos.payment",
    "pos_timbro.checkout_allocation",
    "pos_timbro.checkout_attempt",
    "pos_timbro.checkout_refund",
    "pos_timbro.fiscal_reference_outbox",
)
_POS_ORDER_HISTORY_FIELDS = (
    "timbro_source_id",
    "timbro_operation_id",
    "timbro_fiscal_number",
    "timbro_accepted_at",
    "timbro_signed_document_sha256",
    "timbro_signed_document_artifact_id",
    "timbro_printed_representation_sha256",
    "timbro_printed_representation_artifact_id",
    "checkout_attempt_id",
    "checkout_payment_id",
    "checkout_refund_id",
)
_POS_ORDER_HISTORY_STATES = (("timbro_operation_status", "not_queued"),)


class PosTimbroModuleLifecycle(models.Model):
    _inherit = "ir.module.module"

    def _timbro_preflight_module_removal(self, module_names):
        result = super()._timbro_preflight_module_removal(module_names)
        if "pos_timbro" in module_names:
            self._timbro_assert_no_pos_retained_history()
        return result

    def _timbro_assert_no_pos_retained_history(self, *, protect_writers=False):
        if not self.env.is_system():
            raise AccessDenied()
        if protect_writers:
            self._timbro_lock_history_tables(_POS_HISTORY_MODELS)

        current_env = self.sudo().env
        if self._timbro_has_pos_retained_history(current_env):
            self._timbro_raise_history_retention_error(self.env)
        with self.env.registry.cursor(readonly=False) as cr:
            fresh_env = api.Environment(cr, api.SUPERUSER_ID, self.env.context)
            if self._timbro_has_pos_retained_history(fresh_env):
                self._timbro_raise_history_retention_error(self.env)

    @classmethod
    def _timbro_has_pos_retained_history(cls, env):
        has_history = any(
            cls._timbro_model_has_rows(env, model_name)
            for model_name in (
                "pos_timbro.checkout_allocation",
                "pos_timbro.checkout_attempt",
                "pos_timbro.checkout_refund",
                "pos_timbro.fiscal_reference_outbox",
            )
        )
        has_history = has_history or cls._timbro_model_has_fields(
            env,
            "pos.order",
            _POS_ORDER_HISTORY_FIELDS,
            _POS_ORDER_HISTORY_STATES,
        )
        has_history = has_history or cls._timbro_model_has_fields(
            env,
            "pos.payment",
            ("timbro_checkout_allocation_id",),
        )
        has_history = has_history or cls._timbro_model_has_fields(
            env,
            "l10n_do_timbro.outbox",
            ("pos_order_id",),
        )
        return has_history or cls._timbro_model_has_fields(env, "account.move", ("timbro_pos_fiscal_origin_id",))

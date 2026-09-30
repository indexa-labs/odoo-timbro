# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import AccessError

from .l10n_latam_document_type import DOCUMENT_TYPE_NAMES
from .readiness_projection import AUTHORIZATION_STATES, DOCUMENT_TYPES, UNAVAILABLE_REASONS

UNAVAILABLE_REASON_LABELS = {
    "authorization_missing": "Falta el rango de la DGII",
    "authorization_not_active": "La autorización no está activa",
    "authorization_not_verified": "La autorización no está verificada",
    "authorization_not_observed": "No se ha observado la autorización",
    "range_exhausted": "Rango agotado",
    "authorization_expiration_invalid": "Vencimiento inválido",
    "authorization_expired": "Autorización vencida",
    "authorization_range_overlap": "Rangos superpuestos",
}
AUTHORIZATION_STATE_LABELS = {
    "active": "Activa",
    "suspended": "Suspendida",
    "cancelled": "Cancelada",
    "superseded": "Reemplazada",
    "exhausted": "Agotada",
    "conflicting": "En conflicto",
}


class TimbroNumberingReadiness(models.Model):
    _name = "l10n_do_timbro.numbering_readiness"
    _description = "Disponibilidad de numeración fiscal de Timbro"
    _order = "document_type"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="cascade")
    document_type = fields.Selection(
        [(code, f"{DOCUMENT_TYPE_NAMES[code]} (E{code})") for code in DOCUMENT_TYPES],
        string="Tipo de comprobante",
        required=True,
        readonly=True,
    )
    status = fields.Selection(
        [("unknown", "Sin revisar"), ("ready", "Listo"), ("action_required", "Requiere atención")],
        string="Estado",
        required=True,
        default="unknown",
        readonly=True,
    )
    unavailable_reason = fields.Selection(
        [(reason, UNAVAILABLE_REASON_LABELS[reason]) for reason in sorted(UNAVAILABLE_REASONS)],
        string="Qué falta",
        readonly=True,
    )
    authorization_id = fields.Char(string="Autorización", readonly=True)
    authorization_state = fields.Selection(
        [(state, AUTHORIZATION_STATE_LABELS[state]) for state in sorted(AUTHORIZATION_STATES)],
        string="Estado de la autorización",
        readonly=True,
    )
    starts_at = fields.Char(string="Inicio", readonly=True)
    ends_at = fields.Char(string="Fin", readonly=True)
    next_available_sequence = fields.Char(string="Siguiente disponible", readonly=True)
    remaining_capacity = fields.Char(string="Disponibles", readonly=True)
    expires_on = fields.Date(string="Vence", readonly=True)
    effective_on = fields.Date(string="Vigente al", readonly=True)
    checked_at = fields.Datetime(string="Verificado", readonly=True)

    _company_document_unique = models.Constraint(
        "unique(company_id, document_type)",
        "Cada negocio tiene un solo estado por tipo de comprobante.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get("l10n_do_timbro_readiness_internal"):
            raise AccessError(self.env._("Este estado lo actualiza solo la conexión con Timbro."))
        return super().create(vals_list)

    def write(self, values):
        if not self.env.su or not self.env.context.get("l10n_do_timbro_readiness_internal"):
            raise AccessError(self.env._("Este estado lo actualiza solo la conexión con Timbro."))
        return super().write(values)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_internal_readiness_update(self):
        if not self.env.su or not self.env.context.get("l10n_do_timbro_readiness_internal"):
            raise AccessError(self.env._("Este estado lo actualiza solo la conexión con Timbro."))

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import os

from odoo import _, fields, models
from odoo.exceptions import UserError


class ResCompany(models.Model):
    _inherit = "res.company"

    timbro_origin = fields.Char(
        string="Timbro HTTPS origin",
        help="Origen HTTPS exacto para la API fiscal de Timbro",
    )
    timbro_source_connection_id = fields.Char(
        string="Timbro source connection ID",
        readonly=True,
        copy=False,
        help="Identificador no secreto que Timbro entrega al completar la conexion",
    )
    timbro_credential_parameter = fields.Char(
        string="Credential environment variable",
        copy=False,
        groups="base.group_system",
        help="Variable opcional del entorno con la credencial de esta empresa; si falta, el conector se bloquea",
    )
    timbro_environment = fields.Selection(
        [("sandbox", "Pruebas"), ("certification", "Certificacion"), ("production", "Produccion")],
        string="Entorno fiscal de Timbro",
        default="sandbox",
        required=True,
        copy=False,
    )
    timbro_connection_state = fields.Selection(
        [
            ("not_configured", "No configurada"),
            ("pending", "Autorizacion pendiente"),
            ("connected", "Conectada"),
            ("blocked", "Bloqueada"),
        ],
        default="not_configured",
        readonly=True,
        copy=False,
        tracking=True,
    )
    timbro_readiness_message = fields.Text(readonly=True, copy=False)
    timbro_last_checked_at = fields.Datetime(readonly=True, copy=False)
    timbro_fiscal_readiness_state = fields.Selection(
        [
            ("unknown", "Sin verificar"),
            ("not_ready", "No listo"),
            ("ready", "Listo"),
            ("action_required", "Requiere atencion"),
        ],
        default="unknown",
        readonly=True,
        copy=False,
    )
    timbro_payment_readiness_state = fields.Selection(
        [
            ("not_configured", "No configurado"),
            ("pending", "Pendiente"),
            ("ready", "Listo"),
            ("action_required", "Requiere atencion"),
        ],
        default="not_configured",
        readonly=True,
        copy=False,
    )
    timbro_numbering_mode = fields.Selection(
        [("central", "Numeracion administrada por Timbro"), ("external", "Numeracion externa (avanzada)")],
        default="central",
        required=True,
        help="Timbro administra la secuencia por defecto; la numeracion externa exige un rango exclusivo y verificado",
    )
    timbro_commercial_name = fields.Char(string="Timbro commercial name", copy=False)
    timbro_municipality_code = fields.Char(string="Timbro municipality code", copy=False)
    timbro_province_code = fields.Char(string="Timbro province code", copy=False)
    timbro_seller_code = fields.Char(string="Timbro seller code", copy=False)
    timbro_sales_zone = fields.Char(string="Timbro sales zone", copy=False)
    timbro_default_income_type = fields.Selection(
        [(code, code) for code in ("01", "02", "03", "04", "05", "06")],
        string="Timbro default income type", default="01", required=True, copy=False,
    )

    def write(self, values):
        system_managed = {
            "timbro_source_connection_id",
            "timbro_connection_state",
            "timbro_readiness_message",
            "timbro_last_checked_at",
            "timbro_fiscal_readiness_state",
            "timbro_payment_readiness_state",
        }.intersection(values)
        if system_managed and not self.env.context.get("l10n_do_timbro_connection_internal"):
            raise UserError(_("Timbro connection and readiness fields are managed by the connector"))
        protected = {"timbro_origin", "timbro_environment", "vat"}.intersection(values)
        if protected and not self.env.context.get("l10n_do_timbro_connection_internal"):
            for company in self:
                if company.timbro_connection_state in {"pending", "connected"} and any(
                    values[field] != company[field] for field in protected
                ):
                    raise UserError(
                        _("Cancel or replace the Timbro connection before changing its origin, environment, or RNC")
                    )
        return super().write(values)

    def _timbro_source_credential(self):
        self.ensure_one()
        key = self.timbro_credential_parameter
        if key:
            return os.environ.get(key)
        return self.env["ir.config_parameter"].sudo().get_param(
            self.env["l10n_do_timbro.connection_attempt"]._company_credential_key(self.id)
        ) or None

    def action_timbro_connect(self):
        self.ensure_one()
        attempt = self.env["l10n_do_timbro.connection_attempt"]._start_for_company(self)
        if attempt.state == "pending_approval" and attempt.verification_uri:
            return attempt.action_open_verification()
        return {
            "type": "ir.actions.act_window",
            "name": _("Conexion con Timbro"),
            "res_model": "l10n_do_timbro.connection_attempt",
            "res_id": attempt.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_timbro_connection_attempts(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Conexiones con Timbro"),
            "res_model": "l10n_do_timbro.connection_attempt",
            "view_mode": "list,form",
            "domain": [("company_id", "=", self.id)],
            "context": {"default_company_id": self.id},
        }

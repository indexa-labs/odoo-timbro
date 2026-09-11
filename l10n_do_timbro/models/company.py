# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import os
from urllib.parse import urlparse, urlunparse

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .client import TimbroClient, TimbroHttpError
from .readiness_projection import normalize_readiness


class ResCompany(models.Model):
    _inherit = "res.company"

    timbro_origin = fields.Char(
        string="Origen HTTPS de Timbro",
        help="Origen HTTPS exacto para la API fiscal de Timbro",
    )
    timbro_source_connection_id = fields.Char(
        string="ID de conexión de origen de Timbro",
        readonly=True,
        copy=False,
        help="Identificador no secreto que Timbro entrega al completar la conexión",
    )
    timbro_credential_parameter = fields.Char(
        string="Variable de entorno de credencial",
        copy=False,
        groups="base.group_system",
        help="Nombre obligatorio de la variable de entorno que contiene la credencial sensible; Odoo nunca guarda su valor",
    )
    timbro_environment = fields.Selection(
        [("sandbox", "Pruebas"), ("certification", "Certificación"), ("production", "Producción")],
        string="Entorno fiscal de Timbro",
        default="sandbox",
        required=True,
        copy=False,
    )
    timbro_connection_state = fields.Selection(
        [
            ("not_configured", "No configurada"),
            ("pending", "Autorización pendiente"),
            ("connected", "Conectada"),
            ("blocked", "Bloqueada"),
        ],
        string="Estado de conexión Timbro",
        default="not_configured",
        readonly=True,
        copy=False,
        tracking=True,
    )
    timbro_readiness_message = fields.Text(string="Mensaje de disponibilidad", readonly=True, copy=False)
    timbro_last_checked_at = fields.Datetime(string="Última verificación", readonly=True, copy=False)
    timbro_legal_issuer_id = fields.Char(string="ID del emisor legal Timbro", readonly=True, copy=False)
    timbro_custody_readiness_state = fields.Selection(
        [
            ("unknown", "Sin verificar"),
            ("not_configured", "No configurada"),
            ("awaiting_certificate_registration", "Esperando certificado"),
            ("unobserved", "Sin observación reciente"),
            ("ready", "Lista"),
            ("unavailable", "No disponible"),
        ],
        string="Disponibilidad de custodia Timbro",
        default="unknown",
        readonly=True,
        copy=False,
    )
    timbro_fiscal_readiness_state = fields.Selection(
        [
            ("unknown", "Sin verificar"),
            ("not_ready", "No listo"),
            ("partial", "Listo parcialmente"),
            ("ready", "Listo"),
            ("action_required", "Requiere atención"),
        ],
        string="Disponibilidad fiscal Timbro",
        default="unknown",
        readonly=True,
        copy=False,
    )
    timbro_payment_readiness_state = fields.Selection(
        [
            ("not_configured", "No configurado"),
            ("pending", "Pendiente"),
            ("ready", "Listo"),
            ("action_required", "Requiere atención"),
        ],
        string="Disponibilidad de pagos Timbro",
        default="not_configured",
        readonly=True,
        copy=False,
    )
    timbro_received_sync_cursor = fields.Char(string="Cursor de sincronización recibida", readonly=True, copy=False)
    timbro_received_sync_source_connection_id = fields.Char(string="ID de conexión de origen recibida", readonly=True, copy=False)
    timbro_received_sync_environment = fields.Selection(
        [("sandbox", "Pruebas"), ("certification", "Certificación"), ("production", "Producción")],
        string="Entorno de sincronización recibida",
        readonly=True,
        copy=False,
    )
    timbro_received_sync_state = fields.Selection(
        [
            ("not_started", "Sin sincronizar"),
            ("ready", "Sincronizado"),
            ("retry", "Reintentando"),
            ("action_required", "Requiere atención"),
        ],
        string="Estado de sincronización recibida",
        default="not_started",
        readonly=True,
        copy=False,
    )
    timbro_received_last_sync_at = fields.Datetime(string="Última sincronización recibida", readonly=True, copy=False)
    timbro_received_sync_error = fields.Text(string="Error de sincronización recibida", readonly=True, copy=False)
    timbro_numbering_mode = fields.Selection(
        [("central", "Numeración administrada por Timbro"), ("external", "Numeración externa (avanzada)")],
        string="Modo de numeración Timbro",
        default="central",
        required=True,
        help="Timbro administra la secuencia por defecto; la numeración externa exige un rango exclusivo y verificado",
    )
    timbro_numbering_readiness_ids = fields.One2many(
        "l10n_do_timbro.numbering_readiness",
        "company_id",
        string="Disponibilidad de numeración fiscal",
        readonly=True,
        copy=False,
    )
    timbro_commercial_name = fields.Char(string="Nombre comercial del emisor", copy=False)
    timbro_municipality_code = fields.Char(string="Código de municipio del emisor", copy=False)
    timbro_province_code = fields.Char(string="Código de provincia del emisor", copy=False)
    timbro_seller_code = fields.Char(string="Código del vendedor", copy=False)
    timbro_sales_zone = fields.Char(string="Zona de ventas", copy=False)
    timbro_default_income_type = fields.Selection(
        [(code, code) for code in ("01", "02", "03", "04", "05", "06")],
        string="Tipo de ingreso fiscal predeterminado", default="01", required=True, copy=False,
    )

    def _timbro_installation_identity(self):
        """Return the connector-owned identity used by outbound source records.

        Odoo's ``database.uuid`` survives a database copy. Timbro's
        installation identity is deliberately removed by ``neutralize.sql``
        and recreated only by the connection journey, so a restored copy
        cannot silently reuse the original installation's Checkout source
        coordinates.
        """
        self.ensure_one()
        installation_id = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_param("l10n_do_timbro.installation_id")
        )
        if not installation_id:
            raise UserError(
                _(
                    "Connect this Odoo installation to Timbro before creating "
                    "Checkout payments"
                )
            )
        return installation_id

    def write(self, values):
        values = dict(values)
        previous_source_connections = {
            company.id: company.timbro_source_connection_id for company in self
        }
        system_managed = {
            "timbro_source_connection_id",
            "timbro_connection_state",
            "timbro_readiness_message",
            "timbro_last_checked_at",
            "timbro_legal_issuer_id",
            "timbro_custody_readiness_state",
            "timbro_fiscal_readiness_state",
            "timbro_payment_readiness_state",
            "timbro_received_sync_cursor",
            "timbro_received_sync_source_connection_id",
            "timbro_received_sync_environment",
            "timbro_received_sync_state",
            "timbro_received_last_sync_at",
            "timbro_received_sync_error",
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
        if "timbro_source_connection_id" in values and any(
            values["timbro_source_connection_id"] != company.timbro_source_connection_id
            for company in self
        ):
            values.setdefault("timbro_legal_issuer_id", False)
            values.setdefault("timbro_custody_readiness_state", "unknown")
            values.setdefault("timbro_fiscal_readiness_state", "not_ready")
            values.setdefault("timbro_last_checked_at", False)
        result = super().write(values)
        if "timbro_source_connection_id" in values:
            for company in self:
                previous = previous_source_connections[company.id]
                if previous != company.timbro_source_connection_id:
                    company.timbro_numbering_readiness_ids.sudo().with_context(
                        l10n_do_timbro_readiness_internal=True
                    ).unlink()
                if previous and previous != company.timbro_source_connection_id:
                    company._timbro_quarantine_replaced_received_work(previous)
        return result

    def _timbro_quarantine_replaced_received_work(self, previous_source_connection_id):
        self.ensure_one()
        message = _(
            "This work belongs to a replaced Timbro connection; review it before continuing"
        )
        documents = self.env["l10n_do_timbro.received_document"].sudo().search([
            ("company_id", "=", self.id),
            ("source_connection_id", "=", previous_source_connection_id),
            ("hydration_state", "in", ("metadata_pending", "artifact_pending", "retry", "processing")),
        ])
        if documents:
            documents.with_context(l10n_do_timbro_received_internal=True).write({
                "hydration_state": "action_required",
                "next_attempt_at": False,
                "lease_token": False,
                "lease_until": False,
                "last_error_code": "received_document_source_connection_changed",
                "last_error_message": message,
            })
        responses = self.env["l10n_do_timbro.received_response_outbox"].sudo().search([
            ("company_id", "=", self.id),
            ("source_connection_id", "=", previous_source_connection_id),
            ("state", "in", ("pending", "retry", "processing")),
        ])
        if responses:
            responses.with_context(l10n_do_timbro_received_internal=True).write({
                "state": "blocked",
                "next_attempt_at": False,
                "lease_token": False,
                "lease_until": False,
                "last_error_code": "received_document_source_connection_changed",
                "last_error_message": message,
            })

    def _timbro_source_credential(self):
        self.ensure_one()
        key = (self.timbro_credential_parameter or "").strip()
        return os.environ.get(key) if key else None

    def _timbro_readiness_client(self):
        self.ensure_one()
        return TimbroClient(self.timbro_origin, self._timbro_source_credential())

    def _timbro_apply_readiness(self, projection):
        self.ensure_one()
        checked_at = fields.Datetime.now()
        Readiness = self.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(
            l10n_do_timbro_readiness_internal=True
        )
        existing = {
            row.document_type: row
            for row in Readiness.search([("company_id", "=", self.id)])
        }
        for values in projection["rows"]:
            complete_values = {
                "company_id": self.id,
                "document_type": values["document_type"],
                "status": values["status"],
                "unavailable_reason": values.get("unavailable_reason") or False,
                "authorization_id": values.get("authorization_id") or False,
                "authorization_state": values.get("authorization_state") or False,
                "starts_at": values.get("starts_at") or False,
                "ends_at": values.get("ends_at") or False,
                "next_available_sequence": values.get("next_available_sequence") or False,
                "remaining_capacity": values.get("remaining_capacity") or False,
                "expires_on": values.get("expires_on") or False,
                "effective_on": values["effective_on"],
                "checked_at": checked_at,
            }
            row = existing.pop(values["document_type"], None)
            if row:
                row.write(complete_values)
            else:
                Readiness.create(complete_values)
        if existing:
            Readiness.browse([row.id for row in existing.values()]).unlink()

        # External numbering is supplied and checked on each source document;
        # central Timbro ranges are therefore not an applicable readiness gate
        # in that mode. Keep projecting all ten rows for visibility and future
        # mode changes, while evaluating only the applicable authority here.
        applicable_rows = [] if self.timbro_numbering_mode == "external" else projection["rows"]
        ready_count = sum(row["status"] == "ready" for row in applicable_rows)
        custody_status = projection["custody_status"]
        if custody_status == "ready" and self.timbro_numbering_mode == "external":
            fiscal_state = "ready"
            message = _(
                "Certificado disponible; la numeración externa se verificará en cada comprobante"
            )
        elif custody_status == "ready" and ready_count == len(applicable_rows):
            fiscal_state = "ready"
            message = _("Certificado y rangos disponibles para los diez tipos de e-CF")
        elif custody_status == "ready" and ready_count:
            fiscal_state = "partial"
            message = _(
                "Certificado disponible; %(ready)s de %(total)s tipos de e-CF tienen numeración lista",
                ready=ready_count,
                total=len(applicable_rows),
            )
        elif custody_status == "unavailable":
            fiscal_state = "action_required"
            message = _("La custodia del certificado no está disponible; revísala en Timbro")
        elif custody_status == "ready":
            fiscal_state = "action_required"
            message = _("El certificado está disponible, pero ningún rango fiscal está listo")
        else:
            fiscal_state = "not_ready"
            message = _("Completa la configuración del certificado y la numeración en Timbro")
        self.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "timbro_legal_issuer_id": projection["legal_issuer_id"],
            "timbro_custody_readiness_state": custody_status,
            "timbro_fiscal_readiness_state": fiscal_state,
            "timbro_readiness_message": message,
            "timbro_last_checked_at": checked_at,
        })

    def _timbro_refresh_readiness(self, *, raise_on_error=False):
        self.ensure_one()
        try:
            if self.timbro_connection_state != "connected" or not self.timbro_source_connection_id:
                raise TimbroHttpError(
                    "connection_not_ready",
                    "Connect this Odoo company to Timbro before checking readiness",
                    retryable=False,
                    action="Complete the Timbro connection",
                )
            client = self._timbro_readiness_client()
            projection = normalize_readiness(
                client.numbering_readiness(),
                client.certificate_custody_readiness(),
                source_connection_id=self.timbro_source_connection_id,
                environment=self.timbro_environment,
            )
            self._timbro_apply_readiness(projection)
            return True
        except TimbroHttpError as error:
            blocked = error.status in {401, 403} or error.code == "credential_missing"
            values = {
                "timbro_readiness_message": _(
                    "No fue posible verificar la preparación fiscal: %(message)s",
                    message=str(error),
                ),
                "timbro_last_checked_at": fields.Datetime.now(),
            }
            if blocked:
                values.update({
                    "timbro_connection_state": "blocked",
                    "timbro_fiscal_readiness_state": "action_required",
                })
            self.sudo().with_context(l10n_do_timbro_connection_internal=True).write(values)
            if raise_on_error:
                raise UserError(f"{values['timbro_readiness_message']}. {error.action}") from error
            return False

    def action_timbro_refresh_readiness(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(_("Only a system administrator can refresh Timbro readiness"))
        self._timbro_refresh_readiness(raise_on_error=True)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Estado fiscal actualizado"),
                "message": self.timbro_readiness_message,
                "type": "success" if self.timbro_fiscal_readiness_state in {"ready", "partial"} else "warning",
                "sticky": False,
            },
        }

    def action_timbro_manage_numbering(self):
        self.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(_("Only a system administrator can manage Timbro numbering"))
        attempt = self.env["l10n_do_timbro.connection_attempt"].sudo().search([
            ("company_id", "=", self.id),
            ("source_connection_id", "=", self.timbro_source_connection_id),
            ("state", "=", "connected"),
            ("verification_uri", "!=", False),
        ], limit=1)
        parsed = urlparse(attempt.verification_uri or "")
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise UserError(_("Reconnect this company to obtain its secure Timbro workspace link"))
        url = urlunparse((parsed.scheme, parsed.netloc, "/onboarding/numeracion", "", "", ""))
        return {"type": "ir.actions.act_url", "url": url, "target": "new"}

    @api.model
    def _cron_timbro_refresh_readiness(self):
        companies = self.sudo().search([("timbro_connection_state", "=", "connected")], limit=50)
        for company in companies:
            with self.env.cr.savepoint():
                company._timbro_refresh_readiness()

    def action_timbro_connect(self):
        self.ensure_one()
        attempt = self.env["l10n_do_timbro.connection_attempt"]._start_for_company(self)
        if attempt.state == "pending_approval" and attempt.verification_uri:
            return attempt.action_open_verification()
        return {
            "type": "ir.actions.act_window",
            "name": _("Conexión con Timbro"),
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

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import uuid
from datetime import timedelta
from urllib.parse import urlparse

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from psycopg2.errors import UniqueViolation
from timbro_invoices import TimbroError, WebhookVerificationError

from .client import TimbroRefusal, recoverable
from .company import ENVIRONMENTS, timbro_origin
from .retry import retry_delay
from .webhook_verification import body_digest, verify_event


def _callback_error(code, *, retryable=False):
    return TimbroRefusal(
        code,
        "No pudimos configurar o aplicar los avisos de Timbro",
        retryable=retryable,
        action="Revisa la conexión con Timbro; Odoo conserva la consulta de estado como respaldo.",
    )


class TimbroWebhookBinding(models.Model):
    _name = "l10n_do_timbro.webhook_binding"
    _description = "Conexión privada para avisos de Timbro"

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="restrict")
    source_connection_id = fields.Char(required=True, readonly=True)
    organization_id = fields.Char(required=True, readonly=True)
    environment = fields.Selection(ENVIRONMENTS, required=True, readonly=True)
    service_origin = fields.Char(required=True, readonly=True)
    token = fields.Char(required=True, readonly=True, default=lambda self: str(uuid.uuid4()))
    url = fields.Char(required=True, readonly=True)
    registration_key = fields.Char(required=True, readonly=True, default=lambda self: str(uuid.uuid4()))
    endpoint_id = fields.Char(readonly=True)
    secret = fields.Char(readonly=True)
    state = fields.Selection(
        [("pending", "Pendiente"), ("registering", "Registrando"), ("active", "Activa"), ("blocked", "Revisar")],
        default="pending",
        required=True,
        readonly=True,
    )
    attempt_count = fields.Integer(default=0, readonly=True)
    next_attempt_at = fields.Datetime(default=fields.Datetime.now, readonly=True)
    lease_token = fields.Char(readonly=True)
    lease_until = fields.Datetime(readonly=True)
    last_error_code = fields.Char(readonly=True)

    _token_unique = models.Constraint("unique(token)", "El receptor de avisos ya existe.")
    _source_unique = models.Constraint(
        "unique(company_id, source_connection_id, environment, service_origin)",
        "Esta conexión ya tiene un receptor de avisos.",
    )

    @api.model
    def _ensure_for_company(self, company, custody):
        base_url = self.env["ir.config_parameter"].sudo().get_str("web.base.url") or ""
        parsed = urlparse(base_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            return self.browse()
        if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            return self.browse()
        namespace = company._timbro_source_namespace()
        existing = self.sudo().search([("company_id", "=", company.id), *[(k, "=", v) for k, v in namespace.items()]])
        if existing:
            return existing
        try:
            organization_id = str(uuid.UUID(custody["organization_id"]))
        except (KeyError, AttributeError, TypeError, ValueError) as error:
            raise UserError(self.env._("Timbro envió una organización que Odoo no reconoce.")) from error
        token = str(uuid.uuid4())
        binding = (
            self.sudo()
            .with_context(timbro_internal_webhook=True)
            .create(
                {
                    "company_id": company.id,
                    **namespace,
                    "organization_id": organization_id,
                    "token": token,
                    "url": f"{base_url.rstrip('/')}/timbro/webhook/{token}",
                }
            )
        )
        self.env.ref("l10n_do_timbro.ir_cron_timbro_webhook").sudo()._trigger()
        return binding

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get("timbro_internal_webhook"):
            raise AccessError(self.env._("Los avisos los configura solo la conexión con Timbro."))
        self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro")
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su or not self.env.context.get("timbro_internal_webhook"):
            raise AccessError(self.env._("Los avisos los configura solo la conexión con Timbro."))
        if {
            "company_id",
            "source_connection_id",
            "organization_id",
            "environment",
            "service_origin",
            "token",
            "url",
            "registration_key",
        }.intersection(vals):
            raise AccessError(self.env._("La conexión original del receptor no se puede cambiar."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_retained_binding(self):
        if self:
            raise AccessError(self.env._("La conexión original del receptor no se puede borrar."))

    def _is_current(self):
        self.ensure_one()
        return (
            not self.company_id._timbro_connection_blocker()
            and self.source_connection_id == self.company_id.timbro_source_connection_id
            and self.environment == self.company_id.timbro_environment
            and self.service_origin == timbro_origin().rstrip("/")
        )

    def _client(self):
        if not self._is_current():
            raise _callback_error("webhook_connection_changed")
        return self.company_id._timbro_readiness_client()

    def _register_claimed(self):
        self.ensure_one()
        token = self.lease_token
        try:
            result = self._client().register_webhook(self.url, self.registration_key)
            endpoint = result["webhookEndpoint"]
            if (
                endpoint["sourceConnectionId"] != self.source_connection_id
                or endpoint["environment"] != self.environment
                or endpoint["url"] != self.url
                or endpoint["status"] != "active"
            ):
                raise _callback_error("webhook_registration_scope_mismatch")
            endpoint_id = str(uuid.UUID(endpoint["id"]))
            secret = result.get("signingSecret") or self.secret
            if not secret:
                raise _callback_error("webhook_signing_secret_unavailable")
            values = {"endpoint_id": endpoint_id, "secret": secret, "state": "active", "last_error_code": False}
        except TimbroError as error:
            values = {
                "state": "pending" if recoverable(error) else "blocked",
                "last_error_code": error.code,
                "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count),
            }
        except (KeyError, TypeError, ValueError):
            values = {"state": "blocked", "last_error_code": "webhook_registration_invalid"}
        if not self.try_lock_for_update():
            return
        self.invalidate_recordset()
        if self.state == "registering" and self.lease_token == token:
            self.with_context(timbro_internal_webhook=True).write(
                {**values, "lease_token": False, "lease_until": False}
            )

    def _receive(self, body, headers):
        self.ensure_one()
        if self.state != "active" or not self._is_current():
            raise WebhookVerificationError("the webhook connection is no longer current", reason="scope_mismatch")
        event = verify_event(
            body,
            headers,
            secret=self.secret,
            organization_id=self.organization_id,
            environment=self.environment,
            source_connection_id=self.source_connection_id,
        )
        Receipt = self.env["l10n_do_timbro.webhook_receipt"].sudo()
        domain = [("binding_id", "=", self.id), ("event_id", "=", event["id"])]
        digest = body_digest(body)
        existing = Receipt.search(domain, limit=1)
        if not existing:
            try:
                with self.env.cr.savepoint():
                    existing = Receipt.with_context(timbro_internal_webhook=True).create(
                        {
                            "binding_id": self.id,
                            "event_id": event["id"],
                            "sequence": event["sequence"],
                            "event_type": event["type"],
                            "operation_id": event["operation_id"],
                            "body_sha256": digest,
                            "payload_json": body.decode("utf-8"),
                            "state": "pending" if event["operation_id"] else "unsupported",
                        }
                    )
            except UniqueViolation:
                existing = Receipt.search(domain, limit=1)
        if existing.body_sha256 != digest:
            raise WebhookVerificationError("another delivery already used this event id", reason="id_mismatch")
        self.env.ref("l10n_do_timbro.ir_cron_timbro_webhook").sudo()._trigger()
        return existing

    @api.model
    def _claim_registration(self):
        self.env.flush_all()
        now = fields.Datetime.now()
        token = str(uuid.uuid4())
        self.env.cr.execute(
            f"""UPDATE {self._table} SET state = 'registering', lease_token = %s,
                lease_until = %s, attempt_count = attempt_count + 1
              WHERE id = (SELECT id FROM {self._table}
                WHERE (state = 'pending' AND next_attempt_at <= %s)
                   OR (state = 'registering' AND lease_until <= %s)
                ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING id""",
            (token, now + timedelta(minutes=5), now, now),
        )
        result = self.env.cr.fetchone()
        self.invalidate_model()
        return self.browse(result[0]) if result else self.browse()

    @api.model
    def _cron_process(self, limit=20):
        for _index in range(limit):
            binding = self._claim_registration()
            if not binding:
                break
            self.env["ir.cron"]._commit_progress()
            binding._register_claimed()
            if not self.env["ir.cron"]._commit_progress(1):
                return
        self.env["l10n_do_timbro.webhook_receipt"]._cron_process(limit=limit)


class TimbroWebhookReceipt(models.Model):
    _name = "l10n_do_timbro.webhook_receipt"
    _description = "Recibo interno de un aviso fiscal"

    binding_id = fields.Many2one("l10n_do_timbro.webhook_binding", required=True, ondelete="restrict", index=True)
    event_id = fields.Char(required=True, readonly=True)
    sequence = fields.Char(required=True, readonly=True)
    event_type = fields.Char(required=True, readonly=True)
    operation_id = fields.Char(readonly=True)
    body_sha256 = fields.Char(required=True, readonly=True)
    payload_json = fields.Text(required=True, readonly=True)
    state = fields.Selection(
        [
            ("pending", "Pendiente"),
            ("processing", "Procesando"),
            ("processed", "Aplicado"),
            ("blocked", "Revisar"),
            ("unsupported", "Aviso no reconocido"),
        ],
        default="pending",
        required=True,
        readonly=True,
    )
    next_attempt_at = fields.Datetime(default=fields.Datetime.now, readonly=True)
    attempt_count = fields.Integer(default=0, readonly=True)
    lease_token = fields.Char(readonly=True)
    lease_until = fields.Datetime(readonly=True)
    last_error_code = fields.Char(readonly=True)

    _delivery_unique = models.Constraint("unique(binding_id, event_id)", "Este aviso ya fue recibido.")

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get("timbro_internal_webhook"):
            raise AccessError(self.env._("Los recibos los guarda solo la conexión con Timbro."))
        self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro")
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su or not self.env.context.get("timbro_internal_webhook"):
            raise AccessError(self.env._("Los recibos los actualiza solo la conexión con Timbro."))
        if {
            "binding_id",
            "event_id",
            "sequence",
            "event_type",
            "operation_id",
            "body_sha256",
            "payload_json",
        }.intersection(vals):
            raise AccessError(self.env._("El aviso original no se puede cambiar."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_retained_receipt(self):
        if self:
            raise AccessError(self.env._("Los recibos fiscales no se pueden borrar."))

    def _process_claimed(self):
        self.ensure_one()
        token = self.lease_token
        try:
            projection = self.binding_id._client().invoices.retrieve(self.operation_id)
            source = projection["source"]
            if projection["id"] != self.operation_id or projection["environment"] != self.binding_id.environment:
                raise _callback_error("webhook_operation_scope_mismatch")
            outbox = (
                self.env["l10n_do_timbro.outbox"]
                .sudo()
                .search(
                    [
                        ("company_id", "=", self.binding_id.company_id.id),
                        ("source_connection_id", "=", self.binding_id.source_connection_id),
                        ("environment", "=", self.binding_id.environment),
                        ("service_origin", "=", self.binding_id.service_origin),
                        ("source_id", "=", source["id"]),
                        ("source_version", "=", source["version"]),
                    ],
                    limit=1,
                )
            )
            if not outbox:
                raise _callback_error("webhook_source_not_retained")
            values = {"state": "processed", "last_error_code": False}
        except TimbroError as error:
            outbox = self.env["l10n_do_timbro.outbox"]
            values = {
                "state": "pending" if recoverable(error) else "blocked",
                "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count),
                "last_error_code": error.code,
            }
        except (KeyError, TypeError, ValueError):
            outbox = self.env["l10n_do_timbro.outbox"]
            values = {"state": "blocked", "last_error_code": "webhook_operation_invalid"}
        if not self.try_lock_for_update():
            return
        self.invalidate_recordset()
        if self.state != "processing" or self.lease_token != token:
            return
        if outbox:
            try:
                if not self.binding_id._is_current():
                    raise _callback_error("webhook_connection_changed")
                if not outbox._schedule_authoritative_operation(self.operation_id):
                    values = {"state": "pending", "next_attempt_at": fields.Datetime.now() + timedelta(minutes=1)}
            except TimbroError as error:
                values = {"state": "blocked", "last_error_code": error.code}
        self.with_context(timbro_internal_webhook=True).write({**values, "lease_token": False, "lease_until": False})

    @api.model
    def _claim_next(self):
        self.env.flush_all()
        now = fields.Datetime.now()
        token = str(uuid.uuid4())
        self.env.cr.execute(
            f"""UPDATE {self._table} SET state = 'processing', lease_token = %s,
                lease_until = %s, attempt_count = attempt_count + 1
              WHERE id = (SELECT id FROM {self._table}
                WHERE (state = 'pending' AND next_attempt_at <= %s)
                   OR (state = 'processing' AND lease_until <= %s)
                ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING id""",
            (token, now + timedelta(minutes=5), now, now),
        )
        result = self.env.cr.fetchone()
        self.invalidate_model()
        return self.browse(result[0]) if result else self.browse()

    @api.model
    def _cron_process(self, limit=20):
        for _index in range(limit):
            receipt = self._claim_next()
            if not receipt:
                break
            self.env["ir.cron"]._commit_progress()
            receipt._process_claimed()
            if not self.env["ir.cron"]._commit_progress(1):
                break

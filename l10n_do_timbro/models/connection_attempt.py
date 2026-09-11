# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from odoo import _, api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.modules.module import get_manifest
from psycopg2 import IntegrityError

from .client import TimbroDirectConnectionClient, TimbroHttpError
from .outbox import LeaseLost
from .retry import retry_delay


ACTIVE_STATES = ("queued_create", "pending_approval", "approved", "credential_received", "cancel_requested")
REMOTE_STATES = {"pending", "approved", "exchanged", "confirmed", "expired", "cancelled", "rejected"}
SECRET_KINDS = ("polling_secret", "code_verifier", "pending_credential")
USER_CODE_PATTERN = re.compile(r"^[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{10}$")
_logger = logging.getLogger(__name__)
STATE_SELECTION = [
    ("queued_create", "Preparando conexión"),
    ("pending_approval", "Esperando autorización"),
    ("approved", "Autorizada"),
    ("credential_received", "Confirmando credencial"),
    ("cancel_requested", "Cancelando"),
    ("connected", "Conectada"),
    ("expired", "Vencida"),
    ("cancelled", "Cancelada"),
    ("rejected", "Rechazada"),
    ("action_required", "Requiere atención"),
]


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _utc_naive(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise TimbroHttpError(
            "invalid_connection_response",
            "Timbro returned an invalid connection expiry",
            retryable=True,
            action="Retry the connection request",
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def _remote_state(payload: dict) -> str:
    state = payload.get("state")
    if state not in REMOTE_STATES:
        raise TimbroHttpError(
            "invalid_connection_response",
            "Timbro returned an unknown connection state",
            retryable=True,
            action="Retry the connection operation and inspect Timbro if it persists",
        )
    return state


class TimbroConnectionAttempt(models.Model):
    _name = "l10n_do_timbro.connection_attempt"
    _description = "Intento de conexión saliente de Timbro"
    _order = "create_date desc, id desc"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="cascade")
    active_company_key = fields.Char(readonly=True, copy=False, index=True)
    secret_namespace = fields.Char(required=True, readonly=True, copy=False, index=True)
    client_request_id = fields.Char(required=True, readonly=True, copy=False, index=True)
    installation_id = fields.Char(required=True, readonly=True, copy=False)
    database_id = fields.Char(required=True, readonly=True, copy=False)
    source_company_id = fields.Char(required=True, readonly=True, copy=False)
    company_name = fields.Char(required=True, readonly=True, copy=False)
    company_tax_id = fields.Char(required=True, readonly=True, copy=False)
    software_version = fields.Char(required=True, readonly=True, copy=False)
    environment = fields.Selection(
        [("sandbox", "Pruebas"), ("certification", "Certificación"), ("production", "Producción")],
        required=True,
        readonly=True,
        copy=False,
    )
    code_challenge = fields.Char(required=True, readonly=True, copy=False)
    request_id = fields.Char(readonly=True, copy=False, index=True)
    user_code = fields.Char(readonly=True, copy=False)
    verification_uri = fields.Char(readonly=True, copy=False)
    expires_at = fields.Datetime(readonly=True, copy=False)
    source_connection_id = fields.Char(readonly=True, copy=False, index=True)
    state = fields.Selection(
        STATE_SELECTION,
        required=True,
        default="queued_create",
        readonly=True,
        copy=False,
        index=True,
    )
    resume_state = fields.Selection(
        selection=STATE_SELECTION,
        readonly=True,
        copy=False,
    )
    attempt_count = fields.Integer(default=0, readonly=True, copy=False)
    next_attempt_at = fields.Datetime(default=fields.Datetime.now, readonly=True, copy=False, index=True)
    lease_until = fields.Datetime(readonly=True, copy=False)
    lease_token = fields.Char(readonly=True, copy=False)
    last_error_code = fields.Char(readonly=True, copy=False)
    last_error_message = fields.Text(readonly=True, copy=False)
    completed_at = fields.Datetime(readonly=True, copy=False)

    _client_request_unique = models.Constraint(
        "unique(client_request_id)",
        "A Timbro connection request can be recorded only once.",
    )
    _secret_namespace_unique = models.Constraint(
        "unique(secret_namespace)",
        "A Timbro connection secret namespace can be used only once.",
    )
    _active_company_unique = models.Constraint(
        "unique(active_company_key)",
        "A company can have only one active Timbro connection request.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get("l10n_do_timbro_connection_internal"):
            raise AccessError(_("Timbro connection attempts are created only from the connection workflow"))
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su or not self.env.context.get("l10n_do_timbro_connection_internal"):
            raise AccessError(_("Timbro connection coordination fields cannot be edited directly"))
        return super().write(vals)

    def unlink(self):
        raise AccessError(_("Timbro connection attempts are retained for audit"))

    def _secret_key(self, kind: str) -> str:
        self.ensure_one()
        if kind not in SECRET_KINDS:
            raise ValueError("Unsupported Timbro connection secret kind")
        return f"l10n_do_timbro.connection.{self.secret_namespace}.{kind}"

    def _secret(self, kind: str) -> str | None:
        value = self.env["ir.config_parameter"].sudo().get_param(self._secret_key(kind))
        return value or None

    def _set_secret(self, kind: str, value: str | None) -> None:
        parameters = self.env["ir.config_parameter"].sudo()
        key = self._secret_key(kind)
        if value:
            parameters.set_param(key, value)
        else:
            parameters.search([("key", "=", key)]).unlink()

    def _purge_attempt_secrets(self) -> None:
        for kind in SECRET_KINDS:
            self._set_secret(kind, None)

    @api.model
    def _persistent_identity(self) -> tuple[str, str]:
        parameters = self.env["ir.config_parameter"].sudo()
        database_id = parameters.get_param("database.uuid")
        try:
            database_id = str(uuid.UUID(database_id or ""))
        except (TypeError, ValueError, AttributeError) as exc:
            raise UserError(_("Odoo has no valid database UUID; restore it before connecting Timbro")) from exc
        installation_id = parameters.get_param("l10n_do_timbro.installation_id")
        if not installation_id:
            installation_id = f"odoo-{uuid.uuid4()}"
            parameters.set_param("l10n_do_timbro.installation_id", installation_id)
        return database_id, installation_id

    @api.model
    def _start_for_company(self, company, *, process=True):
        company.ensure_one()
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(_("Only an Odoo administrator can connect Timbro"))
        if not (company.timbro_credential_parameter or "").strip():
            raise ValidationError(_(
                "Configure the name of the deployment credential environment variable before starting hosted Timbro authorization"
            ))
        active = self.sudo().search(
            [("company_id", "=", company.id), ("state", "in", ACTIVE_STATES)],
            order="create_date desc, id desc",
            limit=1,
        )
        if active:
            return active
        if company.timbro_connection_state == "connected":
            if company.timbro_credential_parameter and not company._timbro_source_credential():
                raise UserError(_("Restore the configured credential environment variable before reconnecting Timbro"))
            raise UserError(_("This company is already connected to Timbro"))
        company_name = (company.name or "").strip()
        if not company_name or len(company_name) > 256:
            raise ValidationError(_("The company name must contain between 1 and 256 characters"))
        tax_id = re.sub(r"\D", "", company.vat or "")
        if len(tax_id) not in (9, 11):
            raise ValidationError(_("Configure the company RNC or cedula before connecting Timbro"))
        try:
            TimbroDirectConnectionClient(company.timbro_origin)
        except TimbroHttpError as error:
            raise ValidationError(_("%(message)s; %(action)s", message=str(error), action=error.action)) from error
        database_id, installation_id = self._persistent_identity()
        verifier = secrets.token_urlsafe(64)
        polling_secret = secrets.token_urlsafe(32)
        challenge = _base64url(hashlib.sha256(verifier.encode("ascii")).digest())
        namespace = str(uuid.uuid4())
        addon_version = get_manifest("l10n_do_timbro").get("version", "unknown")
        version = f"Odoo {release.version}; l10n_do_timbro {addon_version}"
        try:
            with self.env.cr.savepoint():
                attempt = self.sudo().with_context(l10n_do_timbro_connection_internal=True).create({
                    "company_id": company.id,
                    "active_company_key": str(company.id),
                    "secret_namespace": namespace,
                    "client_request_id": str(uuid.uuid4()),
                    "installation_id": installation_id,
                    "database_id": database_id,
                    "source_company_id": str(company.id),
                    "company_name": company_name,
                    "company_tax_id": tax_id,
                    "software_version": version[:64],
                    "environment": company.timbro_environment,
                    "code_challenge": challenge,
                })
        except IntegrityError:
            # A concurrent administrator may have created the active attempt
            # after the search above. Reuse that durable request instead of
            # surfacing a database constraint failure.
            concurrent = self.sudo().search(
                [("company_id", "=", company.id), ("state", "in", ACTIVE_STATES)],
                order="create_date desc, id desc",
                limit=1,
            )
            if concurrent:
                return concurrent
            raise
        attempt._set_secret("code_verifier", verifier)
        attempt._set_secret("polling_secret", polling_secret)
        company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "timbro_connection_state": "pending",
            "timbro_fiscal_readiness_state": "not_ready",
            "timbro_payment_readiness_state": "not_configured",
            "timbro_readiness_message": _("Open Timbro to authorize this Odoo company"),
        })
        if process:
            # Persist the immutable request and its secrets before the first HTTP
            # effect. The same request identity and secrets make a lost response replayable.
            self.env.flush_all()
            self.env.cr.commit()
            attempt._process_now()
        return attempt

    def _direct_client(self):
        self.ensure_one()
        return TimbroDirectConnectionClient(self.company_id.timbro_origin)

    def _request_payload(self) -> dict:
        self.ensure_one()
        polling_secret = self._secret("polling_secret")
        if not polling_secret:
            raise TimbroHttpError(
                "connection_secret_missing",
                "The connection polling secret is unavailable",
                retryable=False,
                action="Cancel this request and start a new Timbro connection",
            )
        return {
            "client_request_id": self.client_request_id,
            "installation_id": self.installation_id,
            "database_id": self.database_id,
            "company_id": self.source_company_id,
            "company_name": self.company_name,
            "company_tax_id": self.company_tax_id,
            "software_version": self.software_version,
            "environment": self.environment,
            "code_challenge": self.code_challenge,
            "polling_secret": polling_secret,
        }

    def _assert_lease(self, token: str) -> None:
        self.env.cr.execute(
            f"SELECT id FROM {self._table} WHERE id = %s AND lease_token = %s FOR UPDATE",
            (self.id, token),
        )
        if not self.env.cr.fetchone():
            raise LeaseLost("The Timbro connection lease is no longer owned by this worker.")

    def _fenced_write(self, token: str, values: dict) -> None:
        values = {field: (None if value is False else value) for field, value in values.items()}
        self.env.cr.execute(
            f"UPDATE {self._table} SET {', '.join(f'{field} = %s' for field in values)} "
            "WHERE id = %s AND lease_token = %s",
            (*values.values(), self.id, token),
        )
        if self.env.cr.rowcount != 1:
            raise LeaseLost("The Timbro connection lease is no longer owned by this worker.")
        self.invalidate_recordset(list(values))

    def _finish_step(self, token: str, state: str, **values) -> None:
        self._fenced_write(token, {
            "state": state,
            "resume_state": False,
            "last_error_code": False,
            "last_error_message": False,
            "lease_until": False,
            "lease_token": False,
            **values,
        })

    def _validate_request_identity(self, payload: dict) -> None:
        if payload.get("request_id") != self.request_id:
            raise TimbroHttpError(
                "connection_identity_mismatch",
                "Timbro returned a different connection request identity",
                retryable=False,
                action="Cancel this request and contact Timbro support",
            )

    @staticmethod
    def _validated_user_code(payload: dict) -> str:
        user_code = str(payload.get("user_code") or "")
        if not USER_CODE_PATTERN.fullmatch(user_code):
            raise TimbroHttpError(
                "invalid_connection_response",
                "Timbro returned an invalid authorization code",
                retryable=True,
                action="Retry the connection request",
            )
        return user_code

    @staticmethod
    def _validated_source_connection_id(payload: dict) -> str:
        source_connection_id = str(payload.get("source_connection_id") or "")
        try:
            return str(uuid.UUID(source_connection_id))
        except (ValueError, AttributeError) as exc:
            raise TimbroHttpError(
                "invalid_connection_response",
                "Timbro returned an invalid source connection identity",
                retryable=True,
                action="Retry the connection operation",
            ) from exc

    def _process_create(self, client, token: str) -> None:
        payload = client.create(self._request_payload())
        request_id = str(payload.get("request_id") or "")
        try:
            uuid.UUID(request_id)
        except (ValueError, AttributeError) as exc:
            raise TimbroHttpError(
                "invalid_connection_response",
                "Timbro returned an invalid request identity",
                retryable=True,
                action="Retry the connection request",
            ) from exc
        if payload.get("polling_secret") not in (None, self._secret("polling_secret")):
            raise TimbroHttpError(
                "connection_secret_mismatch",
                "Timbro did not replay the same connection secret",
                retryable=False,
                action="Cancel this request and contact Timbro support",
            )
        verification_uri = str(payload.get("verification_uri") or "")
        parsed = urlparse(verification_uri)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.fragment:
            raise TimbroHttpError(
                "invalid_verification_uri",
                "Timbro returned an unsafe verification link",
                retryable=False,
                action="Check the configured Timbro origin and contact support",
            )
        self._assert_lease(token)
        self._finish_step(
            token,
            "pending_approval",
            request_id=request_id,
            user_code=self._validated_user_code(payload),
            verification_uri=verification_uri,
            expires_at=_utc_naive(payload.get("expires_at")),
            next_attempt_at=fields.Datetime.now() + timedelta(seconds=15),
        )

    def _process_poll(self, client, token: str) -> None:
        polling_secret = self._secret("polling_secret")
        if not polling_secret:
            raise TimbroHttpError(
                "connection_secret_missing",
                "The connection polling secret is unavailable",
                retryable=False,
                action="Cancel this request and start a new Timbro connection",
            )
        payload = client.poll(self.request_id, polling_secret)
        self._validate_request_identity(payload)
        remote_state = _remote_state(payload)
        expires_at = _utc_naive(payload.get("expires_at"))
        self._assert_lease(token)
        if remote_state == "pending":
            self._finish_step(
                token,
                "pending_approval",
                expires_at=expires_at,
                next_attempt_at=fields.Datetime.now() + timedelta(seconds=15),
            )
        elif remote_state in {"approved", "exchanged"}:
            source_connection_id = self._validated_source_connection_id(payload)
            self._finish_step(
                token,
                "approved",
                expires_at=expires_at,
                source_connection_id=source_connection_id,
                next_attempt_at=fields.Datetime.now(),
            )
        elif remote_state == "confirmed":
            credential_parameter = (self.company_id.timbro_credential_parameter or "").strip()
            credential_action = _(
                "Copy the one-time Source credential from Timbro into deployment secret %(parameter)s, restart Odoo, then refresh fiscal readiness",
                parameter=credential_parameter or _("the configured credential environment variable"),
            )
            self._finish_step(
                token,
                "action_required",
                last_error_code="credential_recovery_required",
                last_error_message=_(
                    "Timbro confirmed the connection, but Odoo has no retained credential; contact Timbro support"
                ),
                lease_until=False,
                lease_token=False,
            )
            self.company_id.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
                "timbro_connection_state": "connected",
                "timbro_fiscal_readiness_state": "action_required",
                "timbro_readiness_message": _(
                    "The connection is confirmed but its credential is unavailable. %(action)s",
                    action=credential_action,
                ),
            })
        else:
            self._finish_step(
                token,
                remote_state,
                active_company_key=False,
                completed_at=fields.Datetime.now(),
                next_attempt_at=False,
            )
            self._purge_attempt_secrets()
            self.company_id.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
                "timbro_connection_state": "blocked" if remote_state == "rejected" else "not_configured",
                "timbro_fiscal_readiness_state": "action_required" if remote_state == "rejected" else "not_ready",
                "timbro_readiness_message": {
                    "expired": _("The Timbro authorization expired; start a new connection"),
                    "cancelled": _("The Timbro authorization was cancelled"),
                    "rejected": _("Timbro rejected the connection request; review it before trying again"),
                }[remote_state],
            })

    def _process_exchange(self, client, token: str) -> None:
        verifier = self._secret("code_verifier")
        polling_secret = self._secret("polling_secret")
        if not verifier or not polling_secret:
            raise TimbroHttpError(
                "connection_secret_missing",
                "The connection exchange secret is unavailable",
                retryable=False,
                action="Cancel this request and start a new Timbro connection",
            )
        payload = client.exchange(self.request_id, polling_secret, verifier)
        self._validate_request_identity(payload)
        remote_state = _remote_state(payload)
        source_connection_id = self._validated_source_connection_id(payload)
        if self.source_connection_id and source_connection_id != self.source_connection_id:
            raise TimbroHttpError(
                "connection_identity_mismatch",
                "Timbro returned a different source connection during exchange",
                retryable=False,
                action="Contact Timbro support before retrying this connection",
            )
        credential = payload.get("credential")
        if remote_state != "exchanged" or not isinstance(credential, str) or not credential:
            raise TimbroHttpError(
                "invalid_connection_response",
                "Timbro did not return the approved pending credential",
                retryable=True,
                action="Retry the connection exchange",
            )
        self._assert_lease(token)
        self._set_secret("pending_credential", credential)
        self._finish_step(
            token,
            "credential_received",
            source_connection_id=source_connection_id,
            next_attempt_at=fields.Datetime.now(),
        )

    def _process_confirm(self, client, token: str) -> None:
        credential = self._secret("pending_credential")
        if not credential:
            raise TimbroHttpError(
                "connection_credential_missing",
                "The pending connection credential is unavailable",
                retryable=False,
                action="Cancel this request and start a new Timbro connection",
            )
        payload = client.confirm(self.source_connection_id, credential)
        if payload.get("source_connection_id") != self.source_connection_id or payload.get("confirmed") is not True:
            raise TimbroHttpError(
                "connection_identity_mismatch",
                "Timbro did not confirm the expected source connection",
                retryable=False,
                action="Contact Timbro support before retrying this connection",
            )
        self._assert_lease(token)
        credential_parameter = (self.company_id.timbro_credential_parameter or "").strip()
        credential_available = bool(credential_parameter and self.company_id._timbro_source_credential())
        company_values = {
            "timbro_source_connection_id": self.source_connection_id,
            "timbro_connection_state": "connected",
            "timbro_fiscal_readiness_state": "not_ready" if credential_available else "action_required",
            "timbro_payment_readiness_state": "not_configured",
            "timbro_readiness_message": _(
                "Connection confirmed; configure and verify fiscal numbering before issuing documents"
            ) if credential_available else _(
                "Connection confirmed, but no usable credential was found. Copy the one-time Source credential from Timbro into deployment secret %(parameter)s, restart Odoo, then refresh fiscal readiness",
                parameter=credential_parameter or _("the configured credential environment variable"),
            ),
            "timbro_last_checked_at": fields.Datetime.now(),
        }
        self.company_id.sudo().with_context(l10n_do_timbro_connection_internal=True).write(company_values)
        self._purge_attempt_secrets()
        self._finish_step(
            token,
            "connected",
            active_company_key=False,
            completed_at=fields.Datetime.now(),
            next_attempt_at=False,
        )

    def _process_cancel(self, client, token: str) -> None:
        polling_secret = self._secret("polling_secret")
        if self.request_id and polling_secret:
            client.cancel(self.request_id, polling_secret)
        self._assert_lease(token)
        self._purge_attempt_secrets()
        self._finish_step(
            token,
            "cancelled",
            active_company_key=False,
            completed_at=fields.Datetime.now(),
            next_attempt_at=False,
        )
        self.company_id.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "timbro_connection_state": "not_configured",
            "timbro_fiscal_readiness_state": "not_ready",
            "timbro_readiness_message": _("The Timbro connection request was cancelled"),
        })

    def _write_error(self, token: str, error: TimbroHttpError, stage: str) -> None:
        state = stage if error.retryable else "action_required"
        self._fenced_write(token, {
            "state": state,
            "resume_state": stage if not error.retryable else False,
            "last_error_code": error.code,
            "last_error_message": f"{error}. {error.action}",
            "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count),
            "lease_until": False,
            "lease_token": False,
        })
        if not error.retryable:
            self.company_id.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
                "timbro_connection_state": "blocked",
                "timbro_fiscal_readiness_state": "action_required",
                "timbro_readiness_message": f"{error}. {error.action}",
            })

    def _process_claimed(self) -> None:
        self.ensure_one()
        token = self.lease_token
        stage = self.state
        try:
            with self.env.cr.savepoint():
                client = self._direct_client()
                if stage == "queued_create":
                    self._process_create(client, token)
                elif stage == "pending_approval":
                    self._process_poll(client, token)
                elif stage == "approved":
                    self._process_exchange(client, token)
                elif stage == "credential_received":
                    self._process_confirm(client, token)
                elif stage == "cancel_requested":
                    self._process_cancel(client, token)
        except TimbroHttpError as error:
            try:
                self._write_error(token, error, stage)
            except LeaseLost:
                return
        except LeaseLost:
            return
        except Exception:
            _logger.exception(
                "Unexpected Timbro connection worker failure for attempt %s at stage %s",
                self.id,
                stage,
            )
            internal = TimbroHttpError(
                "connection_worker_failure",
                "The Odoo connection worker could not complete this step",
                retryable=True,
                action="Inspect the Odoo server log; the connection worker will retry",
            )
            try:
                self._write_error(token, internal, stage)
            except LeaseLost:
                return

    @api.model
    def _claim(self, attempt_id=None):
        now = fields.Datetime.now()
        token = str(uuid.uuid4())
        attempt_filter = "AND id = %s" if attempt_id else ""
        params = [now, now]
        if attempt_id:
            params.append(attempt_id)
        self.env.cr.execute(
            f"""UPDATE {self._table}
                   SET attempt_count = attempt_count + 1,
                       lease_token = %s,
                       lease_until = %s
                 WHERE id = (
                   SELECT id FROM {self._table}
                    WHERE state IN %s
                      AND next_attempt_at <= %s
                      AND (lease_until IS NULL OR lease_until <= %s)
                      {attempt_filter}
                    ORDER BY next_attempt_at, id
                    FOR UPDATE SKIP LOCKED LIMIT 1
                 )
             RETURNING id""",
            (token, now + timedelta(minutes=5), tuple(ACTIVE_STATES), *params),
        )
        claimed = self.env.cr.fetchone()
        if not claimed:
            return self.browse()
        self.env.cr.commit()
        record = self.browse(claimed[0])
        record.invalidate_recordset(["attempt_count", "lease_token", "lease_until"])
        return record

    def _process_now(self):
        self.ensure_one()
        claimed = self._claim(self.id)
        if claimed:
            claimed._process_claimed()
            self.env.cr.commit()
        self.invalidate_recordset()
        return self

    @api.model
    def _cron_drain(self, limit=20):
        for _index in range(limit):
            claimed = self._claim()
            if not claimed:
                break
            claimed._process_claimed()
            self.env.cr.commit()
        return True

    def action_open_verification(self):
        self.ensure_one()
        if self.state != "pending_approval" or not self.verification_uri:
            raise UserError(_("This connection request has no active authorization link"))
        return {"type": "ir.actions.act_url", "url": self.verification_uri, "target": "new"}

    def action_retry(self):
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(_("Only an Odoo administrator can retry a Timbro connection"))
        for attempt in self:
            if attempt.state != "action_required" or attempt.resume_state not in ACTIVE_STATES:
                raise UserError(_("This connection request cannot be retried"))
            attempt.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
                "state": attempt.resume_state,
                "resume_state": False,
                "next_attempt_at": fields.Datetime.now(),
                "last_error_code": False,
                "last_error_message": False,
            })
            attempt.company_id.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
                "timbro_connection_state": "pending"
            })
        return True

    def action_cancel(self):
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(_("Only an Odoo administrator can cancel a Timbro connection"))
        for attempt in self:
            if attempt.state not in ACTIVE_STATES and attempt.state != "action_required":
                raise UserError(_("This connection request can no longer be cancelled"))
            if not attempt.request_id:
                attempt._purge_attempt_secrets()
                attempt.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
                    "state": "cancelled",
                    "active_company_key": False,
                    "completed_at": fields.Datetime.now(),
                    "next_attempt_at": False,
                })
                attempt.company_id.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
                    "timbro_connection_state": "not_configured",
                    "timbro_fiscal_readiness_state": "not_ready",
                    "timbro_readiness_message": _("The Timbro connection request was cancelled"),
                })
            else:
                attempt.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
                    "state": "cancel_requested",
                    "resume_state": False,
                    "next_attempt_at": fields.Datetime.now(),
                })
        return True

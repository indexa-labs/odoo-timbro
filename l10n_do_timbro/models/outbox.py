# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import json
import logging
import uuid
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from psycopg2 import IntegrityError
from psycopg2.errors import SerializationFailure

from .client import TimbroHttpError
from .company import ENVIRONMENTS, timbro_origin
from .projection import normalize_projection
from .retry import retry_delay

_logger = logging.getLogger(__name__)
ARTIFACT_NAMES = {"signed_complete_document": "XML firmado", "printed_representation": "PDF"}

NUMBERING_NOT_READY = "numbering_not_ready"
NUMBERING_NOT_READY_MESSAGE = (
    "Odoo la envía cuando la DGII autorice el rango de numeración de este tipo de comprobante."
)


class LeaseLost(RuntimeError):
    pass


class TimbroOutbox(models.Model):
    _name = "l10n_do_timbro.outbox"
    _description = "Comprobante por enviar a Timbro"
    _order = "next_attempt_at, id"
    _check_company_auto = True
    _admitted_source_fields = frozenset(
        {
            "company_id",
            "move_id",
            "source_id",
            "source_version",
            "payload_json",
            "source_connection_id",
            "environment",
            "service_origin",
        }
    )

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="restrict")
    move_id = fields.Many2one(
        "account.move",
        string="Factura",
        required=True,
        index=True,
        ondelete="restrict",
        check_company=True,
    )
    source_id = fields.Char(string="Referencia enviada a Timbro", required=True, index=True, readonly=True)
    source_version = fields.Char(string="Versión enviada a Timbro", required=True, index=True, readonly=True)
    payload_json = fields.Text(string="Datos enviados", required=True, readonly=True)
    source_connection_id = fields.Char(string="Conexión de origen", readonly=True, copy=False)
    environment = fields.Selection(ENVIRONMENTS, string="Ambiente de origen", readonly=True, copy=False)
    service_origin = fields.Char(string="Servicio de origen", readonly=True, copy=False)
    operation_id = fields.Char(string="Emisión en Timbro", readonly=True, index=True)
    state = fields.Selection(
        [
            ("pending", "Por enviar"),
            ("processing", "Enviando"),
            ("retry", "Esperando otro intento"),
            ("succeeded", "Enviada"),
            ("blocked", "Requiere atención"),
        ],
        string="Estado",
        required=True,
        default="pending",
        index=True,
        readonly=True,
    )
    attempt_count = fields.Integer(string="Intentos", default=0, readonly=True)
    failure_count = fields.Integer(default=0, readonly=True)
    next_attempt_at = fields.Datetime(string="Próximo intento", default=fields.Datetime.now, readonly=True, index=True)
    lease_until = fields.Datetime(readonly=True)
    lease_token = fields.Char(readonly=True, copy=False)
    last_error_code = fields.Char(string="Código del último problema", readonly=True)
    last_error_message = fields.Text(string="Último problema", readonly=True)
    submitted_at = fields.Datetime(string="Enviada", readonly=True)
    completed_at = fields.Datetime(string="Terminada", readonly=True)

    _source_version_company_unique = models.Constraint(
        "unique(company_id, source_id, source_version)",
        "Esta versión del comprobante ya está por enviar.",
    )

    _operation_company_unique = models.Constraint(
        "unique(company_id, operation_id)",
        "Esta emisión de Timbro ya pertenece a otro comprobante.",
    )

    @api.model
    def _create_from_move(self, move, request):
        move.ensure_one()
        move.check_access("write")
        if not move.try_lock_for_update(allow_referencing=True):
            raise UserError(self.env._("This invoice is being processed. Try again shortly"))
        return self._admit_request(
            request,
            {"company_id": move.company_id.id, "move_id": move.id},
            move._timbro_source_namespace(),
        )

    @api.model
    def _admit_request(self, request, origin_values, source_namespace):
        """Retain one typed origin and exact request for the source coordinate."""
        source_id = request["id"]
        version = str(request["version"])
        payload = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        existing = self.search(
            [
                ("company_id", "=", origin_values["company_id"]),
                ("source_id", "=", source_id),
                ("source_version", "=", version),
            ],
            limit=1,
        )
        if existing:
            same_origin = all(
                (existing[field].id if self._fields[field].type == "many2one" else existing[field]) == value
                for field, value in origin_values.items()
            )
            if not same_origin or existing.payload_json != payload:
                raise UserError(
                    self.env._(
                        "This document differs from its saved fiscal version. "
                        "Check its status in Timbro before correcting it"
                    )
                )
            return existing
        company = self.env["res.company"].browse(origin_values["company_id"])
        company.check_access("read")
        return (
            self.sudo()
            .with_context(timbro_internal_outbox=True)
            .create(
                {
                    **origin_values,
                    **source_namespace,
                    "source_id": source_id,
                    "source_version": version,
                    "payload_json": payload,
                }
            )
        )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get("timbro_internal_outbox"):
            raise AccessError(self.env._("Los comprobantes por enviar se crean solo al confirmar su origen."))
        self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro")
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su or not self.env.context.get("timbro_internal_outbox"):
            raise AccessError(self.env._("Los comprobantes por enviar los actualiza solo la conexión con Timbro."))
        if self._admitted_source_fields.intersection(vals):
            raise AccessError(self.env._("The admitted document and its fiscal content cannot be changed"))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_retained_fiscal_source(self):
        if not self:
            return
        raise AccessError(self.env._("Los comprobantes por enviar no se pueden borrar."))

    def _request_reconciliation(self):
        self.ensure_one()
        if not self.try_lock_for_update():
            raise UserError(self.env._("This fiscal submission is being checked. Try again shortly."))
        self.invalidate_recordset()
        if self.state != "processing":
            self.with_context(timbro_internal_outbox=True).write(
                {"state": "retry", "next_attempt_at": fields.Datetime.now(), "completed_at": False}
            )
        self.env.ref("l10n_do_timbro.ir_cron_timbro_outbox_drain")._trigger()

    def _schedule_authoritative_operation(self, operation_id):
        self.ensure_one()
        if not self.try_lock_for_update():
            return False
        self.invalidate_recordset()
        if self.operation_id and self.operation_id != operation_id:
            raise TimbroHttpError(
                "webhook_operation_conflict",
                "El aviso identifica otra emisión para este comprobante",
                retryable=False,
                action="Revisa su estado en Timbro antes de continuar.",
            )
        # An early callback can supersede the worker still awaiting its POST response.
        self.with_context(timbro_internal_outbox=True).write(
            {
                "operation_id": operation_id,
                "submitted_at": self.submitted_at or fields.Datetime.now(),
                "state": "retry",
                "next_attempt_at": fields.Datetime.now(),
                "lease_token": False,
                "lease_until": False,
                "completed_at": False,
            }
        )
        self.env.ref("l10n_do_timbro.ir_cron_timbro_outbox_drain")._trigger()
        return True

    def _client(self):
        self.ensure_one()
        if (
            not self.source_connection_id
            or not self.environment
            or not self.service_origin
            or self.source_connection_id != self.company_id.timbro_source_connection_id
            or self.environment != self.company_id.timbro_environment
            or self.service_origin != timbro_origin().rstrip("/")
        ):
            raise TimbroHttpError(
                "source_connection_changed",
                "La conexión cambió desde que se guardó el comprobante",
                retryable=False,
                action="Revisa su estado en la conexión original de Timbro antes de continuar.",
            )
        return self.company_id._timbro_readiness_client() if self.operation_id else self.company_id._timbro_client()

    def _origin_record(self):
        """Return the native owner of this admitted fiscal source."""
        self.ensure_one()
        return self.move_id

    def _fenced_write(self, lease_token, values):
        if self._admitted_source_fields.intersection(values):
            raise AccessError(self.env._("The admitted document and its fiscal content cannot be changed"))
        values = {field: (None if value is False else value) for field, value in values.items()}
        try:
            with self.env.cr.savepoint(flush=False):
                self.env.cr.execute(
                    f"UPDATE {self._table} SET {', '.join(f'{field} = %s' for field in values)} "
                    "WHERE id = %s AND lease_token = %s AND state = 'processing'",
                    (*values.values(), self.id, lease_token),
                )
                updated = self.env.cr.rowcount
        except SerializationFailure as error:
            raise LeaseLost("The outbox changed after this worker's snapshot.") from error
        if updated != 1:
            raise LeaseLost("The outbox lease is no longer owned by this worker.")

    def _assert_lease(self, lease_token):
        try:
            with self.env.cr.savepoint(flush=False):
                self.env.cr.execute(
                    f"SELECT id FROM {self._table} "
                    "WHERE id = %s AND lease_token = %s AND state = 'processing' FOR UPDATE",
                    (self.id, lease_token),
                )
                owned = self.env.cr.fetchone()
        except SerializationFailure as error:
            raise LeaseLost("The outbox changed after this worker's snapshot.") from error
        if not owned:
            raise LeaseLost("The outbox lease is no longer owned by this worker.")

    def _write_error(self, error, *, blocked=False, lease_token=None):
        attempted_at = fields.Datetime.now()
        last_error_message = f"{error}. {error.action}"
        values = {
            "state": "blocked" if blocked else "retry",
            "next_attempt_at": fields.Datetime.now() + retry_delay(self.failure_count + 1),
            "failure_count": self.failure_count + 1,
            "last_error_code": error.code,
            "last_error_message": last_error_message + (f" (solicitud {error.request_id})" if error.request_id else ""),
            "lease_until": False,
            "lease_token": False,
        }
        if lease_token:
            try:
                self._fenced_write(lease_token, values)
            except LeaseLost:
                return
        else:
            self.with_context(timbro_internal_outbox=True).write(values)
        if blocked:
            origin = self._origin_record().sudo()
            origin.invalidate_recordset(["timbro_operation_status"])
            origin_values = {
                "timbro_last_error_code": error.code,
                "timbro_last_error_message": last_error_message,
                "timbro_last_attempt_at": attempted_at,
            }
            if origin.timbro_operation_status not in {"accepted", "accepted_with_findings"}:
                origin_values["timbro_operation_status"] = "blocked"
            origin.with_context(l10n_do_timbro_internal_projection=True).write(origin_values)

    def _hold_for_review(self, error):
        """Block a row that must not be sent as built, recording why on the row and its native origin."""
        self._write_error(
            TimbroHttpError(error.code, str(error), retryable=False, action=error.action),
            blocked=True,
        )

    def _apply_projection(self, projection):
        origin = self._origin_record()
        normalized = normalize_projection(projection)
        status = normalized["status"]
        fiscal_number = normalized["fiscal_number"]
        operation_id = projection.get("id") or projection.get("operation_id")
        if status in {"accepted", "accepted_with_findings"}:
            missing = [
                name
                for value, name in (
                    (operation_id, "identificador"),
                    (fiscal_number, "e-NCF"),
                    (normalized["accepted_at"], "fecha de aceptación"),
                )
                if not value
            ]
            if missing:
                raise TimbroHttpError(
                    "fiscal_identity_missing",
                    f"Timbro aceptó el comprobante sin enviar: {', '.join(missing)}",
                    retryable=False,
                    action="Revisa el comprobante en Timbro; Odoo la mantiene pendiente.",
                )
        for stored, returned, name in (
            (origin.timbro_operation_id, operation_id, "identificador"),
            (origin.timbro_fiscal_number, fiscal_number, "e-NCF"),
            (origin.timbro_accepted_at, normalized["accepted_at"], "fecha de aceptación"),
        ):
            if stored and returned and str(stored) != str(returned):
                raise TimbroHttpError(
                    "fiscal_identity_conflict",
                    f"Timbro cambió el dato «{name}» que ya tenía el comprobante",
                    retryable=False,
                    action="Revisa el comprobante en Timbro; Odoo no la cambió.",
                )
        values = {
            "timbro_operation_status": status,
            "timbro_last_attempt_at": fields.Datetime.now(),
            "timbro_last_error_code": False,
            "timbro_last_error_message": False,
        }
        if operation_id:
            values["timbro_operation_id"] = operation_id
        if fiscal_number:
            values["timbro_fiscal_number"] = fiscal_number
        if normalized["accepted_at"]:
            values["timbro_accepted_at"] = normalized["accepted_at"]
        diagnostics = projection.get("diagnostics") or []
        if diagnostics:
            first = diagnostics[0] if isinstance(diagnostics[0], dict) else {}
            values.update(
                {
                    "timbro_last_error_code": first.get("code"),
                    "timbro_last_error_message": first.get("message"),
                }
            )
        elif status in {"authority_rejected", "intervention_required", "blocked"}:
            values.update(
                {
                    "timbro_last_error_code": normalized["outcome_name"],
                    "timbro_last_error_message": (
                        "La DGII o Timbro necesitan que revises este comprobante en Timbro antes de continuar."
                    ),
                }
            )
        if projection.get("signed_document"):
            values.update(
                {
                    "timbro_signed_document_status": {
                        "ready": "ready",
                        "unavailable": "unavailable",
                        "not_applicable": "not_applicable",
                    }.get(normalized["signed_status"], "pending"),
                    "timbro_signed_document_sha256": normalized["signed_sha256"],
                }
            )
        if projection.get("printed_representation"):
            values.update(
                {
                    "timbro_printed_representation_status": {
                        "ready": "ready",
                        "unavailable": "unavailable",
                        "not_applicable": "not_applicable",
                    }.get(normalized["printed_status"], "pending"),
                    "timbro_printed_representation_sha256": normalized["printed_sha256"],
                    "timbro_printed_representation_profile": normalized["printed_profile"],
                    "timbro_printed_representation_profile_version": normalized["printed_profile_version"],
                    "timbro_printed_representation_result_code": normalized["printed_result_code"],
                    "timbro_printed_representation_size": normalized["printed_byte_length"],
                    "timbro_printed_representation_page_count": normalized["printed_page_count"],
                }
            )
        origin.sudo().with_context(l10n_do_timbro_internal_projection=True).write(values)
        return normalized

    def _prepare_artifacts(self, client, operation_id, normalized):
        prepared = {}
        if normalized["status"] not in {"accepted", "accepted_with_findings"}:
            return prepared
        for kind, status_key, digest_key, media_type in (
            ("signed_complete_document", "signed_status", "signed_sha256", "application/xml"),
            ("printed_representation", "printed_status", "printed_sha256", "application/pdf"),
        ):
            if normalized[status_key] != "ready" or self._find_artifact_attachment(
                kind, normalized[digest_key], operation_id
            ):
                continue
            try:
                artifact = client.artifact(operation_id, kind)
                if artifact.sha256 != normalized[digest_key]:
                    raise TimbroHttpError(
                        "artifact_projection_mismatch",
                        f"El {ARTIFACT_NAMES[kind]} no coincide con su huella",
                        retryable=True,
                        action="Lo intentaremos otra vez automáticamente.",
                    )
                if artifact.media_type.split(";", 1)[0].strip().lower() != media_type:
                    raise TimbroHttpError(
                        "artifact_media_type_mismatch",
                        f"El {ARTIFACT_NAMES[kind]} llegó en un formato inesperado",
                        retryable=True,
                        action="Lo intentaremos otra vez automáticamente.",
                    )
                prepared[kind] = artifact
            except TimbroHttpError as error:
                prepared[kind] = error
        return prepared

    def _archive_artifacts(self, client, operation_id, normalized, *, prepared=None):
        """Retrieve and archive ready artifacts without changing fiscal authority state."""
        if normalized["status"] not in {"accepted", "accepted_with_findings"}:
            return []
        origin = self._origin_record()
        if prepared is None:
            prepared = self._prepare_artifacts(client, operation_id, normalized)
        specs = (
            (
                "signed_status",
                "signed_sha256",
                "signed_complete_document",
                "application/xml",
                "timbro_signed_document_artifact_id",
            ),
            (
                "printed_status",
                "printed_sha256",
                "printed_representation",
                "application/pdf",
                "timbro_printed_representation_artifact_id",
            ),
        )
        failures = []
        archived_count = 0
        for status_key, digest_key, kind, _media_type, origin_field in specs:
            status = normalized[status_key]
            if status == "not_applicable":
                continue
            if status == "pending":
                failures.append(("artifact_pending", f"El {ARTIFACT_NAMES[kind]} todavía no está listo."))
                continue
            if status == "unavailable":
                failures.append(
                    (
                        "artifact_unavailable",
                        f"El comprobante fue aceptado, pero su {ARTIFACT_NAMES[kind]} todavía no está disponible.",
                    )
                )
                continue
            if status != "ready":
                failures.append(
                    (
                        "artifact_status_invalid",
                        f"Timbro envió un estado desconocido para el {ARTIFACT_NAMES[kind]}.",
                    )
                )
                continue
            existing = self._find_artifact_attachment(kind, normalized[digest_key], operation_id)
            if existing:
                archived_count += 1
                if getattr(origin, origin_field) != existing.timbro_artifact_id:
                    origin.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
                        {
                            origin_field: existing.timbro_artifact_id,
                        }
                    )
                continue
            try:
                artifact = prepared[kind]
                if isinstance(artifact, TimbroHttpError):
                    raise artifact
                attachment = self._create_artifact_attachment(artifact, operation_id, kind)
                archived_count += 1
                origin.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
                    {
                        origin_field: artifact.artifact_id,
                    }
                )
                if not attachment:
                    failures.append(
                        (
                            "artifact_archive_failed",
                            f"No pudimos guardar el {ARTIFACT_NAMES[kind]} en el comprobante.",
                        )
                    )
            except TimbroHttpError as error:
                # Artifact delivery remains retryable even when the operation
                # itself is already accepted. The operation ID is retained and
                # the next drain only polls and retrieves; it never reissues.
                failures.append((error.code, str(error)))
        source_statuses = (normalized["signed_status"], normalized["printed_status"])
        if any(status == "unavailable" for status in source_statuses) or any(
            code != "artifact_pending" for code, _message in failures
        ):
            archive_status = "action_required"
        elif failures and archived_count:
            archive_status = "partial"
        elif failures:
            archive_status = "pending"
        else:
            archive_status = "ready"
        origin.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_artifact_archive_status": archive_status,
            }
        )
        return failures

    def _create_artifact_attachment(self, artifact, operation_id, kind):
        Attachment = self.env["ir.attachment"].sudo()
        origin = self._origin_record()
        identity_domain = [
            ("company_id", "=", self.company_id.id),
            ("timbro_artifact_id", "=", artifact.artifact_id),
        ]
        identity_existing = Attachment.search(identity_domain, limit=1)
        if identity_existing and (
            identity_existing.res_model != origin._name
            or identity_existing.res_id != origin.id
            or identity_existing.timbro_operation_id != operation_id
            or identity_existing.timbro_artifact_kind != kind
            or identity_existing.timbro_artifact_sha256 != artifact.sha256
        ):
            raise TimbroHttpError(
                "artifact_identity_conflict",
                "Este archivo fiscal ya está guardado en otro comprobante",
                retryable=False,
                action="Revisa el archivo adjunto y el comprobante en Timbro antes de intentarlo otra vez.",
            )
        domain = self._artifact_attachment_domain(artifact.artifact_id, artifact.sha256, kind)
        existing = Attachment.search(domain, limit=1)
        if existing:
            return existing
        values = {
            "name": Attachment._timbro_safe_artifact_name(artifact.artifact_id, kind, artifact.media_type),
            "type": "binary",
            "raw": artifact.content,
            "mimetype": artifact.media_type,
            "res_model": origin._name,
            "res_id": origin.id,
            "company_id": self.company_id.id,
            "timbro_artifact_id": artifact.artifact_id,
            "timbro_artifact_kind": kind,
            "timbro_artifact_sha256": artifact.sha256,
            "timbro_operation_id": operation_id,
        }
        try:
            with self.env.cr.savepoint():
                return Attachment.with_context(l10n_do_timbro_internal_artifact=True).create(values)
        except IntegrityError as exc:
            # A concurrent worker may have won the company-scoped identity
            # race. Re-read after the savepoint and reject a different owner
            # instead of turning the accepted operation into worker_failure.
            identity_existing = Attachment.search(identity_domain, limit=1)
            if identity_existing and (
                identity_existing.res_model != origin._name
                or identity_existing.res_id != origin.id
                or identity_existing.timbro_operation_id != operation_id
                or identity_existing.timbro_artifact_kind != kind
                or identity_existing.timbro_artifact_sha256 != artifact.sha256
            ):
                raise TimbroHttpError(
                    "artifact_identity_conflict",
                    "Este archivo fiscal ya está guardado en otro comprobante",
                    retryable=False,
                    action="Revisa el archivo adjunto y el comprobante en Timbro antes de intentarlo otra vez.",
                ) from exc
            if identity_existing:
                return identity_existing
            existing = Attachment.search(domain, limit=1)
            if existing:
                return existing
            raise

    def _artifact_attachment_domain(self, artifact_id, sha256, kind):
        origin = self._origin_record()
        domain = [
            ("company_id", "=", self.company_id.id),
            ("res_model", "=", origin._name),
            ("res_id", "=", origin.id),
            ("timbro_artifact_kind", "=", kind),
            ("timbro_artifact_sha256", "=", sha256),
        ]
        if artifact_id:
            domain.append(("timbro_artifact_id", "=", artifact_id))
        else:
            domain.append(("timbro_artifact_id", "!=", False))
        return domain

    def _find_artifact_attachment(self, kind, sha256, operation_id):
        Attachment = self.env["ir.attachment"].sudo()
        domain = self._artifact_attachment_domain(None, sha256, kind)
        domain.append(("timbro_operation_id", "=", operation_id))
        return Attachment.search(domain, limit=1)

    def _process_claimed(self):
        self.ensure_one()
        lease_token = self.lease_token
        try:
            with self.env.cr.savepoint():
                try:
                    client = self._client()
                    if self.operation_id:
                        projection = client.get(self.operation_id)
                    else:
                        projection = client.issue(json.loads(self.payload_json))
                    operation_id = projection.get("operation_id") or projection.get("id")
                    normalized = normalize_projection(projection)
                    operation_id = operation_id or self.operation_id
                    prepared = self._prepare_artifacts(client, operation_id, normalized) if operation_id else {}
                    # Apply only after network work, under the current worker's fence.
                    self._assert_lease(lease_token)
                    normalized = self._apply_projection(projection)
                    status = normalized["status"]
                    operation_id = operation_id or self.operation_id
                    artifact_failures = (
                        self._archive_artifacts(client, operation_id, normalized, prepared=prepared)
                        if operation_id
                        else []
                    )
                    fiscal_terminal = status in {
                        "accepted",
                        "accepted_with_findings",
                        "rejected",
                        "authority_rejected",
                        "intervention_required",
                        "blocked",
                    }
                    artifacts_pending = status in {"accepted", "accepted_with_findings"} and (
                        normalized["signed_status"] == "pending" or normalized["printed_status"] == "pending"
                    )
                    artifact_unavailable = status in {"accepted", "accepted_with_findings"} and (
                        normalized["signed_status"] == "unavailable" or normalized["printed_status"] == "unavailable"
                    )
                    blocked = status in {"authority_rejected", "intervention_required", "blocked"}
                    if any(code == "artifact_identity_conflict" for code, _message in artifact_failures):
                        blocked = True
                    terminal = fiscal_terminal and not blocked and not artifacts_pending and not artifact_failures
                    healthy_wait = not blocked and all(
                        code == "artifact_pending" for code, _message in artifact_failures
                    )
                    failure_count = 0 if healthy_wait or terminal else self.failure_count + 1
                    settlement = {
                        "state": "blocked" if blocked else ("succeeded" if terminal else "retry"),
                        "next_attempt_at": fields.Datetime.now()
                        + (timedelta(minutes=5) if healthy_wait else retry_delay(failure_count)),
                        "failure_count": failure_count,
                        "completed_at": fields.Datetime.now() if terminal else False,
                        "last_error_code": (
                            artifact_failures[0][0]
                            if artifact_failures
                            else ("artifact_unavailable" if artifact_unavailable else None)
                        ),
                        "last_error_message": (
                            artifact_failures[0][1]
                            if artifact_failures
                            else (
                                "El comprobante fue aceptado, pero su XML firmado o su PDF no está disponible."
                                if artifact_unavailable
                                else None
                            )
                        ),
                        "lease_until": False,
                        "lease_token": False,
                    }
                    if operation_id and not self.operation_id:
                        settlement.update({"operation_id": operation_id, "submitted_at": fields.Datetime.now()})
                    self._fenced_write(lease_token, settlement)
                except TimbroHttpError as error:
                    self._assert_lease(lease_token)
                    if error.status in (401, 403):
                        self.company_id._timbro_mark_key_rejected()
                        error = self.company_id._timbro_connection_hold(self.company_id._timbro_sending_blocker())
                    self._write_error(error, blocked=not error.retryable, lease_token=lease_token)
                except LeaseLost:
                    raise
                except Exception:
                    _logger.exception("Unexpected Timbro outbox failure for row %s", self.id)
                    internal = TimbroHttpError(
                        "worker_failure",
                        "Algo falló al enviar el comprobante a Timbro",
                        retryable=True,
                        action=(
                            "Lo intentaremos otra vez automáticamente; si se repite, revisa el registro del "
                            "servidor de Odoo."
                        ),
                    )
                    self._write_error(internal, lease_token=lease_token)
        except LeaseLost:
            return

    def _held_condition(self):
        return f"""({self._table}.operation_id IS NULL AND EXISTS (
            SELECT 1
              FROM account_move move
              JOIN l10n_latam_document_type document_type
                ON document_type.id = move.l10n_latam_document_type_id
              JOIN res_company company ON company.id = move.company_id
             WHERE move.id = {self._table}.move_id
               AND company.timbro_numbering_mode = 'central'
               AND NOT EXISTS (
                   SELECT 1 FROM l10n_do_timbro_numbering_readiness readiness
                    WHERE readiness.company_id = move.company_id
                      AND readiness.document_type = document_type.code
                      AND readiness.status = 'ready'
               )
        ))"""

    @api.model
    def _claim_next(self, company_ids):
        self.env.flush_all()
        now = fields.Datetime.now()
        held = self._held_condition()
        self.env.cr.execute(
            f"""UPDATE {self._table}
                SET last_error_code = %s, last_error_message = %s
              WHERE state IN ('pending', 'retry')
                AND company_id = ANY(%s)
                AND last_error_code IS DISTINCT FROM %s
                AND {held}""",
            (NUMBERING_NOT_READY, NUMBERING_NOT_READY_MESSAGE, company_ids, NUMBERING_NOT_READY),
        )
        token = str(uuid.uuid4())
        self.env.cr.execute(
            f"""UPDATE {self._table}
                SET state = 'processing', attempt_count = attempt_count + 1,
                    lease_token = %s, lease_until = %s
              WHERE id = (
                SELECT id FROM {self._table}
                 WHERE company_id = ANY(%s)
                   AND ((state IN ('pending', 'retry') AND next_attempt_at <= %s AND NOT {held})
                     OR (state = 'processing' AND lease_until IS NOT NULL AND lease_until <= %s))
                 ORDER BY next_attempt_at, id
                 FOR UPDATE SKIP LOCKED LIMIT 1
              )
            RETURNING id""",
            (token, now + timedelta(minutes=5), company_ids, now, now),
        )
        claimed = self.env.cr.fetchone()
        self.invalidate_model()
        return self.browse(claimed[0]) if claimed else self.browse()

    @api.model
    def _rearm_held(self, company):
        self.env.flush_all()
        self.env.cr.execute(
            f"""UPDATE {self._table}
                SET last_error_code = NULL, last_error_message = NULL, next_attempt_at = %s
              WHERE company_id = %s AND state IN ('pending', 'retry') AND last_error_code = %s""",
            (fields.Datetime.now(), company.id, NUMBERING_NOT_READY),
        )
        self.invalidate_model()

    @api.model
    def _cron_drain(self, limit=20):
        """Claim and commit before every HTTP call; posting never calls this."""
        companies = self.env["res.company"].sudo().search([("timbro_connection_state", "=", "connected")])
        sendable = [company.id for company in companies if not company._timbro_connection_blocker()]
        if not sendable:
            return True
        for _index in range(limit):
            row = self._claim_next(sendable)
            if not row:
                break
            self.env["ir.cron"]._commit_progress()
            row._process_claimed()
            if not self.env["ir.cron"]._commit_progress(1):
                break
        return True

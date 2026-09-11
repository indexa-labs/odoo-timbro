# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import base64
import json
import logging
import uuid
from datetime import timedelta

from odoo import api, fields, models
from psycopg2 import IntegrityError

from .client import TimbroClient, TimbroHttpError
from .projection import normalize_projection
from .retry import retry_delay

_logger = logging.getLogger(__name__)

class LeaseLost(RuntimeError):
    pass


class TimbroOutbox(models.Model):
    _name = "l10n_do_timbro.outbox"
    _description = "Bandeja de salida de operaciones fiscales de Timbro"
    _order = "next_attempt_at, id"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="cascade")
    move_id = fields.Many2one("account.move", required=True, index=True, ondelete="cascade", check_company=True)
    source_id = fields.Char(required=True, index=True, readonly=True)
    source_version = fields.Char(required=True, index=True, readonly=True)
    payload_json = fields.Text(required=True, readonly=True)
    operation_id = fields.Char(readonly=True, index=True)
    state = fields.Selection(
        [("pending", "Pendiente"), ("processing", "Procesando"), ("retry", "Reintentar"),
         ("succeeded", "Completado"), ("blocked", "Bloqueado")],
        required=True, default="pending", index=True, readonly=True,
    )
    attempt_count = fields.Integer(default=0, readonly=True)
    next_attempt_at = fields.Datetime(default=fields.Datetime.now, readonly=True, index=True)
    lease_until = fields.Datetime(readonly=True)
    lease_token = fields.Char(readonly=True, copy=False)
    last_error_code = fields.Char(readonly=True)
    last_error_message = fields.Text(readonly=True)
    submitted_at = fields.Datetime(readonly=True)
    completed_at = fields.Datetime(readonly=True)

    _source_version_company_unique = models.Constraint(
        "unique(company_id, source_id, source_version)",
        "A Source version can only be queued once per company.",
    )

    @api.model
    def _create_from_move(self, move, request):
        source_id = request["id"]
        version = str(request["version"])
        existing = self.search([
            ("company_id", "=", move.company_id.id),
            ("source_id", "=", source_id),
            ("source_version", "=", version),
        ], limit=1)
        if existing:
            expected = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if existing.payload_json != expected:
                # A changed commercial snapshot must receive a new Source
                # coordinate; it can never overwrite an admitted command.
                prior = self.search([
                    ("company_id", "=", move.company_id.id),
                    ("source_id", "=", source_id),
                ], order="id desc", limit=1)
                try:
                    next_version = f"v{int(str(prior.source_version).lstrip('v')) + 1}"
                except (TypeError, ValueError):
                    next_version = f"v{prior.id + 1}"
                request = dict(request, version=next_version)
                version = next_version
                existing = self.search([
                    ("company_id", "=", move.company_id.id),
                    ("source_id", "=", source_id),
                    ("source_version", "=", version),
                ], limit=1)
            else:
                return existing
        if existing:
            return existing
        return self.sudo().with_context(timbro_internal_outbox=True).create({
            "company_id": move.company_id.id,
            "move_id": move.id,
            "source_id": source_id,
            "source_version": version,
            "payload_json": json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        })

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get("timbro_internal_outbox"):
            from odoo.exceptions import AccessError
            raise AccessError("Timbro outbox rows are created only by posted invoice coordination.")
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su or not self.env.context.get("timbro_internal_outbox"):
            from odoo.exceptions import AccessError
            raise AccessError("Timbro outbox coordination fields are immutable outside the worker.")
        return super().write(vals)

    def unlink(self):
        if not self.env.su or not self.env.context.get("timbro_internal_outbox"):
            from odoo.exceptions import AccessError
            raise AccessError("Timbro outbox rows cannot be deleted outside controlled cleanup.")
        return super().unlink()

    def _client(self):
        self.ensure_one()
        company = self.company_id
        return TimbroClient(company.timbro_origin, company._timbro_source_credential())

    def _fenced_write(self, lease_token, values):
        values = {field: (None if value is False else value) for field, value in values.items()}
        self.env.cr.execute(
            f"UPDATE {self._table} SET {', '.join(f'{field} = %s' for field in values)} "
            "WHERE id = %s AND lease_token = %s AND state = 'processing'",
            (*values.values(), self.id, lease_token),
        )
        if self.env.cr.rowcount != 1:
            raise LeaseLost("The outbox lease is no longer owned by this worker.")

    def _assert_lease(self, lease_token):
        self.env.cr.execute(
            f"SELECT id FROM {self._table} WHERE id = %s AND lease_token = %s AND state = 'processing' FOR UPDATE",
            (self.id, lease_token),
        )
        if not self.env.cr.fetchone():
            raise LeaseLost("The outbox lease is no longer owned by this worker.")

    def _write_error(self, error, *, blocked=False, lease_token=None):
        values = {
            "state": "blocked" if blocked else "retry",
            "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count),
            "last_error_code": error.code,
            "last_error_message": f"{error}. Path: {error.path or 'provider'}. Request: {error.request_id or 'unavailable'}. Action: {error.action}",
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

    def _apply_projection(self, projection):
        move = self.move_id
        normalized = normalize_projection(projection)
        status = normalized["status"]
        fiscal_number = normalized["fiscal_number"]
        operation_id = projection.get("id") or projection.get("operation_id")
        if status in {"accepted", "accepted_with_findings"}:
            missing = [
                name for value, name in (
                    (operation_id, "operation identifier"),
                    (fiscal_number, "fiscal number"),
                    (normalized["accepted_at"], "acceptance time"),
                ) if not value
            ]
            if missing:
                raise TimbroHttpError(
                    "fiscal_identity_missing",
                    f"Timbro accepted a fiscal operation without its {', '.join(missing)}",
                    retryable=False,
                    action="Keep the Odoo document pending and reconcile the fiscal operation in Timbro.",
                )
        for stored, returned, name in (
            (move.timbro_operation_id, operation_id, "operation identifier"),
            (move.timbro_fiscal_number, fiscal_number, "fiscal number"),
            (move.timbro_accepted_at, normalized["accepted_at"], "acceptance time"),
        ):
            if stored and returned and str(stored) != str(returned):
                raise TimbroHttpError(
                    "fiscal_identity_conflict",
                    f"Timbro returned a different immutable {name}",
                    retryable=False,
                    action="Keep the Odoo document unchanged and reconcile the fiscal operation in Timbro.",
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
            values.update({"timbro_last_error_code": first.get("code"), "timbro_last_error_message": first.get("message")})
        elif status in {"authority_rejected", "intervention_required", "blocked"}:
            values.update({
                "timbro_last_error_code": normalized["outcome_name"],
                "timbro_last_error_message": "Provider outcome requires operator action before fiscal delivery can continue.",
            })
        if projection.get("signed_document"):
            values.update({
                "timbro_signed_document_status": {
                    "ready": "ready",
                    "unavailable": "unavailable",
                    "not_applicable": "not_applicable",
                }.get(normalized["signed_status"], "pending"),
                "timbro_signed_document_sha256": normalized["signed_sha256"],
            })
        if projection.get("printed_representation"):
            values.update({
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
            })
        move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(values)
        return normalized

    def _archive_artifacts(self, client, operation_id, normalized):
        """Retrieve and archive ready artifacts without changing fiscal authority state."""
        if normalized["status"] not in {"accepted", "accepted_with_findings"}:
            return []
        move = self.move_id
        specs = (
            (
                "signed_status", "signed_sha256", "signed_complete_document", "application/xml",
                "timbro_signed_document_artifact_id",
            ),
            (
                "printed_status", "printed_sha256", "printed_representation", "application/pdf",
                "timbro_printed_representation_artifact_id",
            ),
        )
        failures = []
        archived_count = 0
        for status_key, digest_key, kind, media_type, move_field in specs:
            status = normalized[status_key]
            if status == "not_applicable":
                continue
            if status == "pending":
                failures.append(("artifact_pending", f"The Timbro {kind} artifact is not ready yet."))
                continue
            if status == "unavailable":
                failures.append((
                    "artifact_unavailable",
                    f"The accepted fiscal document has no available {kind} artifact yet.",
                ))
                continue
            if status != "ready":
                failures.append(("artifact_status_invalid", f"The Timbro {kind} artifact has an unsupported status."))
                continue
            existing = self._find_artifact_attachment(kind, normalized[digest_key], operation_id)
            if existing:
                archived_count += 1
                if getattr(move, move_field) != existing.timbro_artifact_id:
                    move.sudo().with_context(l10n_do_timbro_internal_projection=True).write({
                        move_field: existing.timbro_artifact_id,
                    })
                continue
            try:
                artifact = client.artifact(operation_id, kind)
                if artifact.sha256 != normalized[digest_key]:
                    raise TimbroHttpError(
                        "artifact_projection_mismatch",
                        f"The Timbro {kind} artifact differs from the operation projection",
                        retryable=True,
                        action="Retry artifact retrieval and investigate the Timbro service response.",
                    )
                if artifact.media_type.split(";", 1)[0].strip().lower() != media_type:
                    raise TimbroHttpError(
                        "artifact_media_type_mismatch",
                        f"The Timbro {kind} artifact has an unexpected media type",
                        retryable=True,
                        action="Retry artifact retrieval and investigate the Timbro service response.",
                    )
                attachment = self._create_artifact_attachment(artifact, operation_id, kind)
                archived_count += 1
                move.sudo().with_context(l10n_do_timbro_internal_projection=True).write({
                    move_field: artifact.artifact_id,
                })
                # The computed count is cached on account.move during a worker
                # transaction; invalidate it so native invoice controls reflect
                # the newly archived artifact immediately.
                move.invalidate_recordset(["timbro_artifact_attachment_count"])
                if not attachment:
                    failures.append(("artifact_archive_failed", f"The Timbro {kind} artifact could not be archived."))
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
        move.sudo().with_context(l10n_do_timbro_internal_projection=True).write({
            "timbro_artifact_archive_status": archive_status,
        })
        return failures

    def _create_artifact_attachment(self, artifact, operation_id, kind):
        Attachment = self.env["ir.attachment"].sudo()
        identity_domain = [
            ("company_id", "=", self.company_id.id),
            ("timbro_artifact_id", "=", artifact.artifact_id),
        ]
        identity_existing = Attachment.search(identity_domain, limit=1)
        if identity_existing and (
            identity_existing.res_model != "account.move"
            or identity_existing.res_id != self.move_id.id
            or identity_existing.timbro_operation_id != operation_id
            or identity_existing.timbro_artifact_kind != kind
            or identity_existing.timbro_artifact_sha256 != artifact.sha256
        ):
            raise TimbroHttpError(
                "artifact_identity_conflict",
                "The Timbro artifact identity is already archived for another operation",
                retryable=False,
                action="Inspect the archived attachment and reconcile the operation before retrying.",
            )
        domain = self._artifact_attachment_domain(artifact.artifact_id, artifact.sha256, kind)
        existing = Attachment.search(domain, limit=1)
        if existing:
            return existing
        values = {
            "name": Attachment._timbro_safe_artifact_name(artifact.artifact_id, kind, artifact.media_type),
            "type": "binary",
            "datas": base64.b64encode(artifact.content),
            "mimetype": artifact.media_type,
            "res_model": "account.move",
            "res_id": self.move_id.id,
            "company_id": self.company_id.id,
            "timbro_artifact_id": artifact.artifact_id,
            "timbro_artifact_kind": kind,
            "timbro_artifact_sha256": artifact.sha256,
            "timbro_operation_id": operation_id,
        }
        try:
            with self.env.cr.savepoint():
                return Attachment.with_context(l10n_do_timbro_internal_artifact=True).create(values)
        except IntegrityError:
            # A concurrent worker may have won the company-scoped identity
            # race. Re-read after the savepoint and reject a different owner
            # instead of turning the accepted operation into worker_failure.
            identity_existing = Attachment.search(identity_domain, limit=1)
            if identity_existing and (
                identity_existing.res_model != "account.move"
                or identity_existing.res_id != self.move_id.id
                or identity_existing.timbro_operation_id != operation_id
                or identity_existing.timbro_artifact_kind != kind
                or identity_existing.timbro_artifact_sha256 != artifact.sha256
            ):
                raise TimbroHttpError(
                    "artifact_identity_conflict",
                    "The Timbro artifact identity is already archived for another operation",
                    retryable=False,
                    action="Inspect the archived attachment and reconcile the operation before retrying.",
                )
            if identity_existing:
                return identity_existing
            existing = Attachment.search(domain, limit=1)
            if existing:
                return existing
            raise

    def _artifact_attachment_domain(self, artifact_id, sha256, kind):
        domain = [
            ("company_id", "=", self.company_id.id),
            ("res_model", "=", "account.move"),
            ("res_id", "=", self.move_id.id),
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
                    # Hold the row lock through projection and settlement so a
                    # stale worker cannot mutate the move after lease expiry.
                    self._assert_lease(lease_token)
                    normalized = self._apply_projection(projection)
                    status = normalized["status"]
                    operation_id = operation_id or self.operation_id
                    artifact_failures = (
                        self._archive_artifacts(client, operation_id, normalized) if operation_id else []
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
                        normalized["signed_status"] == "pending"
                        or normalized["printed_status"] == "pending"
                    )
                    artifact_unavailable = status in {"accepted", "accepted_with_findings"} and (
                        normalized["signed_status"] == "unavailable"
                        or normalized["printed_status"] == "unavailable"
                    )
                    blocked = status in {"authority_rejected", "intervention_required", "blocked"}
                    if any(code == "artifact_identity_conflict" for code, _message in artifact_failures):
                        blocked = True
                    terminal = fiscal_terminal and not blocked and not artifacts_pending and not artifact_failures
                    settlement = {
                        "state": "blocked" if blocked else ("succeeded" if terminal else "retry"),
                        "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count),
                        "completed_at": fields.Datetime.now() if terminal else False,
                        "last_error_code": (
                            artifact_failures[0][0]
                            if artifact_failures
                            else ("artifact_unavailable" if artifact_unavailable else None)
                        ),
                        "last_error_message": (
                            artifact_failures[0][1] if artifact_failures else (
                                "The fiscal document was accepted, but a required artifact is unavailable."
                                if artifact_unavailable else None
                            )
                        ),
                        "lease_until": False,
                        "lease_token": False,
                    }
                    if operation_id and not self.operation_id:
                        settlement.update({"operation_id": operation_id, "submitted_at": fields.Datetime.now()})
                    self._fenced_write(lease_token, settlement)
                except TimbroHttpError as error:
                    self._write_error(error, blocked=not error.retryable, lease_token=lease_token)
                except LeaseLost:
                    raise
                except Exception as error:
                    _logger.exception("Unexpected Timbro outbox failure for row %s", self.id)
                    internal = TimbroHttpError(
                        "worker_failure",
                        "Unexpected Timbro outbox processing failure",
                        retryable=True,
                        action="Inspect server logs and retry the outbox row.",
                    )
                    self._write_error(internal, lease_token=lease_token)
        except LeaseLost:
            return

    @api.model
    def _cron_drain(self, limit=20):
        """Claim and commit before every HTTP call; posting never calls this."""
        for _index in range(limit):
            now = fields.Datetime.now()
            token = str(uuid.uuid4())
            self.env.cr.execute(
                f"""UPDATE {self._table}
                    SET state = 'processing', attempt_count = attempt_count + 1,
                        lease_token = %s, lease_until = %s
                  WHERE id = (
                    SELECT id FROM {self._table}
                     WHERE ((state IN ('pending', 'retry') AND next_attempt_at <= %s)
                         OR (state = 'processing' AND lease_until IS NOT NULL AND lease_until <= %s))
                     ORDER BY next_attempt_at, id
                     FOR UPDATE SKIP LOCKED LIMIT 1
                  )
                RETURNING id""",
                (token, now + timedelta(minutes=5), now, now),
            )
            claimed = self.env.cr.fetchone()
            if not claimed:
                break
            self.env.cr.commit()
            row = self.browse(claimed[0])
            row._process_claimed()
            self.env.cr.commit()
        return True

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import json
import logging
import time
from datetime import timedelta

from odoo import api, fields, models
from odoo.addons.timbro.models.client import TimbroRefusal, error_text, recoverable
from odoo.addons.timbro.models.timbro_integration import MODES
from odoo.exceptions import AccessError, UserError
from psycopg2 import Error as DatabaseError
from psycopg2 import IntegrityError
from psycopg2.errors import SerializationFailure
from timbro_invoices import AuthenticationError, TimbroError

from ..mapping import request_source_coordinate
from .client import find_invoice
from .projection import normalize_projection

_logger = logging.getLogger(__name__)

# Timbro usually settles a document it is still working on within seconds. Odoo's cron only honours a
# future trigger on its next cycle, up to a minute later, so the drain waits this long for such a document.
HEALTHY_WAIT = timedelta(seconds=5)
DRAIN_WAIT_LIMIT = timedelta(seconds=30)


def concurrent_update(error):
    """Whether a database error comes from another transaction changing the same rows."""
    while error is not None:
        if isinstance(error, SerializationFailure):
            return True
        error = error.__context__
    return False


def retry_delay(failure_count):
    """Bounded exponential delay for transport failures."""
    return timedelta(minutes=min(60, 2 ** min(max(failure_count, 0), 6)))


class TimbroOutbox(models.Model):
    _name = "l10n_do_timbro.outbox"
    _description = "Document queued for Timbro"
    _order = "next_attempt_at, id"
    _check_company_auto = True
    _admitted_source_fields = frozenset(
        {
            "company_id",
            "move_id",
            "source_id",
            "source_version",
            "payload_json",
            "replaces_invoice_id",
        }
    )

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="restrict")
    move_id = fields.Many2one(
        "account.move",
        string="Invoice",
        required=True,
        index=True,
        ondelete="restrict",
        check_company=True,
    )
    source_id = fields.Char(string="Reference sent to Timbro", required=True, index=True, readonly=True)
    source_version = fields.Char(string="Version sent to Timbro", required=True, index=True, readonly=True)
    payload_json = fields.Text(string="Data sent", required=True, readonly=True)
    replaces_invoice_id = fields.Char(string="Replaced invoice in Timbro", readonly=True)
    mode = fields.Selection(MODES, readonly=True, copy=False)
    timbro_invoice_id = fields.Char(string="Invoice in Timbro", readonly=True, index=True)
    state = fields.Selection(
        [
            ("pending", "To send"),
            ("processing", "Sending"),
            ("retry", "Waiting for another attempt"),
            ("succeeded", "Sent"),
            ("blocked", "Action required"),
        ],
        string="Status",
        required=True,
        default="pending",
        index=True,
        readonly=True,
    )
    failure_count = fields.Integer(default=0, readonly=True)
    next_attempt_at = fields.Datetime(string="Next attempt", default=fields.Datetime.now, readonly=True, index=True)
    # A crashed worker's claim expires, so another drain retries the row; a repeated send finds the same invoice.
    lease_until = fields.Datetime(readonly=True)
    last_error_code = fields.Char(string="Last problem code", readonly=True)
    last_error_message = fields.Text(string="Last problem", readonly=True)
    completed_at = fields.Datetime(string="Completed", readonly=True)

    _source_version_company_unique = models.Constraint(
        "unique(company_id, source_id, source_version)",
        "This version of the document is already queued.",
    )

    _timbro_invoice_company_unique = models.Constraint(
        "unique(company_id, timbro_invoice_id)",
        "This Timbro issuance already belongs to another document.",
    )

    @api.model
    def _create_from_move(self, move, request, replaces_invoice_id=None):
        """Retain the move and its exact request for the request's source coordinate."""
        move.ensure_one()
        move.check_access("write")
        if not move.try_lock_for_update(allow_referencing=True):
            raise UserError(self.env._("This invoice is being processed. Try again shortly."))
        source_id, version = request_source_coordinate(request)
        payload = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        existing = self.search(
            [("company_id", "=", move.company_id.id), ("source_id", "=", source_id), ("source_version", "=", version)],
            limit=1,
        )
        if existing:
            if existing.move_id != move or existing.payload_json != payload:
                raise UserError(
                    self.env._(
                        "This document differs from its saved fiscal version. "
                        "Check its status in Timbro before correcting it."
                    )
                )
            return existing
        move.company_id.check_access("read")
        row = (
            self.sudo()
            .with_context(timbro_internal_outbox=True)
            .create(
                {
                    "company_id": move.company_id.id,
                    "move_id": move.id,
                    "mode": move.company_id._timbro_integration().mode,
                    "source_id": source_id,
                    "source_version": version,
                    "payload_json": payload,
                    "replaces_invoice_id": replaces_invoice_id,
                }
            )
        )
        self.env.ref("l10n_do_timbro.ir_cron_timbro_outbox_drain")._trigger()
        return row

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get("timbro_internal_outbox"):
            raise AccessError(self.env._("Queued documents are created only when their source is confirmed."))
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su or not self.env.context.get("timbro_internal_outbox"):
            raise AccessError(self.env._("Queued documents are updated only by the Timbro connection."))
        if self._admitted_source_fields.intersection(vals):
            raise AccessError(self.env._("The admitted document and its fiscal content cannot be changed"))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_retained_fiscal_source(self):
        if not self:
            return
        raise AccessError(self.env._("Queued documents cannot be deleted."))

    def _request_reconciliation(self):
        self.ensure_one()
        # A reissued sale is checked through its current version; the version it replaced stays settled.
        if self.source_version != self.move_id.timbro_source_version:
            return
        if not self.try_lock_for_update():
            raise UserError(self.env._("This fiscal submission is being checked. Try again shortly."))
        self.invalidate_recordset()
        if self.state != "processing":
            self.with_context(timbro_internal_outbox=True).write(
                {"state": "retry", "next_attempt_at": fields.Datetime.now(), "completed_at": False}
            )
        self.env.ref("l10n_do_timbro.ir_cron_timbro_outbox_drain")._trigger()

    def _client(self):
        self.ensure_one()
        if not self.mode:
            # Admitted while disconnected: the first send binds the row to the connected mode.
            self.with_context(timbro_internal_outbox=True).write({"mode": self.company_id._timbro_integration().mode})
        if self.mode != self.company_id._timbro_integration().mode:
            raise TimbroRefusal(
                "connection_mode_changed",
                self.env._("The Timbro connection changed mode since the document was saved"),
                retryable=False,
                action=self.env._("Connect Timbro again in the original mode to send it."),
            )
        return self.company_id._timbro_invoices_client()

    def _write_error(self, error, *, blocked=False):
        attempted_at = fields.Datetime.now()
        last_error_message = error_text(error, self.env)
        values = {
            "state": "blocked" if blocked else "retry",
            "next_attempt_at": fields.Datetime.now() + retry_delay(self.failure_count + 1),
            "failure_count": self.failure_count + 1,
            "last_error_code": error.code,
            "last_error_message": last_error_message,
            "lease_until": False,
        }
        self.with_context(timbro_internal_outbox=True).write(values)
        if blocked:
            move = self.move_id.sudo()
            move.invalidate_recordset(["timbro_invoice_status"])
            move_values = {
                "timbro_last_error_code": error.code,
                "timbro_last_error_message": last_error_message,
                "timbro_last_attempt_at": attempted_at,
            }
            if move.timbro_invoice_status not in {"accepted", "accepted_with_findings"}:
                move_values["timbro_invoice_status"] = "blocked"
            move.with_context(l10n_do_timbro_internal_projection=True).write(move_values)

    def _hold_for_review(self, error):
        """Block a row that must not be sent as built, recording why on the row and its invoice."""
        self._write_error(
            TimbroRefusal(error.code, error.message, action=error.action, params=error.params),
            blocked=True,
        )

    def _apply_projection(self, projection):
        move = self.move_id
        request = json.loads(self.payload_json)
        normalized = normalize_projection(projection, request)
        status = normalized["status"]
        fiscal_number = normalized["fiscal_number"]
        invoice_id = projection.get("id")
        for stored, returned, name in (
            (move.timbro_invoice_id, invoice_id, self.env._("identifier")),
            (move.timbro_fiscal_number, fiscal_number, "e-NCF"),
            (move.timbro_accepted_at, normalized["accepted_at"], self.env._("acceptance date")),
        ):
            if stored and returned and stored != returned:
                raise TimbroRefusal(
                    "fiscal_identity_conflict",
                    self.env._("Timbro changed the “%(name)s” value that the document already had", name=name),
                    retryable=False,
                    action=self.env._("Check the e-CF in Timbro. Odoo did not change it."),
                )
        values = {
            "timbro_invoice_status": status,
            "timbro_last_attempt_at": fields.Datetime.now(),
            "timbro_last_error_code": False,
            "timbro_last_error_message": False,
        }
        if invoice_id:
            values["timbro_invoice_id"] = invoice_id
        if fiscal_number:
            values["timbro_fiscal_number"] = fiscal_number
        if normalized["accepted_at"]:
            values["timbro_accepted_at"] = normalized["accepted_at"]
        if normalized["signature"]:
            values.update(
                {
                    "timbro_security_code": normalized["signature"]["securityCode"],
                    "timbro_signed_at": normalized["signed_at"],
                    "timbro_verification_url": normalized["signature"]["verificationUrl"],
                }
            )
        diagnostics = projection.get("diagnostics") or []
        if diagnostics:
            values.update(
                {
                    "timbro_last_error_code": normalized["diagnostic_code"],
                    "timbro_last_error_message": normalized["diagnostic_message"],
                }
            )
        elif status in {"authority_rejected", "intervention_required", "blocked"}:
            values.update(
                {
                    "timbro_last_error_code": normalized["outcome_name"],
                    "timbro_last_error_message": (
                        self.env._("The DGII or Timbro need you to review this document in Timbro before continuing.")
                    ),
                }
            )
        if projection.get("files", {}).get("xml"):
            values.update(
                {
                    "timbro_xml_status": {
                        "ready": "ready",
                        "unavailable": "unavailable",
                        "not_applicable": "not_applicable",
                    }.get(normalized["signed_status"], "pending"),
                    "timbro_xml_sha256": normalized["signed_sha256"],
                }
            )
        if projection.get("files", {}).get("pdf"):
            values.update(
                {
                    "timbro_pdf_status": {
                        "ready": "ready",
                        "unavailable": "unavailable",
                        "not_applicable": "not_applicable",
                    }.get(normalized["printed_status"], "pending"),
                    "timbro_pdf_sha256": normalized["printed_sha256"],
                }
            )
        newly_accepted = status in {"accepted", "accepted_with_findings"} and move.timbro_invoice_status not in {
            "accepted",
            "accepted_with_findings",
        }
        move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(values)
        if newly_accepted:
            move.sudo()._timbro_accepted()
        return normalized

    def _file_label(self, kind):
        return self.env._("signed XML") if kind == "xml" else self.env._("PDF")

    def _prepare_artifacts(self, client, invoice_id, normalized):
        prepared = {}
        if normalized["status"] not in {"accepted", "accepted_with_findings"}:
            return prepared
        for kind, file_kind, status_key, digest_key in (
            ("xml", "xml", "signed_status", "signed_sha256"),
            ("pdf", "pdf", "printed_status", "printed_sha256"),
        ):
            if normalized[status_key] != "ready" or self._find_artifact_attachment(
                kind, normalized[digest_key], invoice_id
            ):
                continue
            try:
                download = client.invoices.download_xml if file_kind == "xml" else client.invoices.download_pdf
                artifact = download(invoice_id)
                if artifact.headers.file_sha256 != normalized[digest_key]:
                    raise TimbroRefusal(
                        "artifact_projection_mismatch",
                        self.env._(
                            "The %(file)s that Odoo received does not match the one in Timbro",
                            file=self._file_label(kind),
                        ),
                        retryable=True,
                        action=self.env._("We will try again automatically."),
                    )
                prepared[kind] = artifact
            except TimbroError as error:
                prepared[kind] = error
        return prepared

    def _archive_artifacts(self, client, invoice_id, normalized, *, prepared=None):
        """Retrieve and archive ready artifacts without changing fiscal authority state."""
        if normalized["status"] not in {"accepted", "accepted_with_findings"}:
            return []
        move = self.move_id
        if prepared is None:
            prepared = self._prepare_artifacts(client, invoice_id, normalized)
        specs = (
            (
                "signed_status",
                "signed_sha256",
                "xml",
                "application/xml",
            ),
            (
                "printed_status",
                "printed_sha256",
                "pdf",
                "application/pdf",
            ),
        )
        failures = []
        archived_count = 0
        for status_key, digest_key, kind, _media_type in specs:
            status = normalized[status_key]
            if status == "not_applicable":
                continue
            if status == "pending":
                failures.append(
                    ("artifact_pending", self.env._("The %(file)s is not ready yet.", file=self._file_label(kind)))
                )
                continue
            if status == "unavailable":
                failures.append(
                    (
                        "artifact_unavailable",
                        self.env._(
                            "The document was accepted, but its %(file)s is not available yet.",
                            file=self._file_label(kind),
                        ),
                    )
                )
                continue
            if status != "ready":
                failures.append(
                    (
                        "artifact_status_invalid",
                        self.env._("Timbro sent an unknown status for the %(file)s.", file=self._file_label(kind)),
                    )
                )
                continue
            existing = self._find_artifact_attachment(kind, normalized[digest_key], invoice_id)
            if existing:
                archived_count += 1
                continue
            try:
                artifact = prepared[kind]
                if isinstance(artifact, TimbroError):
                    raise artifact
                attachment = self._create_artifact_attachment(artifact, invoice_id, kind)
                archived_count += 1
                if not attachment:
                    failures.append(
                        (
                            "artifact_archive_failed",
                            self.env._("We could not save the %(file)s on the document.", file=self._file_label(kind)),
                        )
                    )
            except TimbroError as error:
                # Artifact delivery remains retryable even when the operation
                # itself is already accepted. The operation ID is retained and
                # the next drain only polls and retrieves; it never reissues.
                failures.append((error.code, error_text(error, self.env)))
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
        move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_files_status": archive_status,
            }
        )
        return failures

    def _create_artifact_attachment(self, artifact, invoice_id, kind):
        Attachment = self.env["ir.attachment"].sudo()
        move = self.move_id
        identity_domain = [
            ("company_id", "=", self.company_id.id),
            ("timbro_invoice_id", "=", artifact.headers.invoice_id),
            ("timbro_file_kind", "=", kind),
        ]
        identity_existing = Attachment.search(identity_domain, limit=1)
        self._check_artifact_identity(identity_existing, move, invoice_id, artifact.headers.file_sha256)
        if identity_existing:
            return identity_existing
        values = {
            "name": Attachment._timbro_fiscal_file_name(move, artifact.headers.invoice_id, kind),
            "type": "binary",
            "raw": artifact.content,
            "mimetype": artifact.media_type,
            "res_model": move._name,
            "res_id": move.id,
            "company_id": self.company_id.id,
            "timbro_invoice_id": artifact.headers.invoice_id,
            "timbro_file_kind": kind,
            "timbro_file_sha256": artifact.headers.file_sha256,
        }
        try:
            with self.env.cr.savepoint():
                return Attachment.with_context(l10n_do_timbro_internal_artifact=True).create(values)
        except IntegrityError:
            # A concurrent worker may have won the company-scoped identity
            # race. Re-read after the savepoint and reject a different owner
            # instead of turning the accepted operation into worker_failure.
            identity_existing = Attachment.search(identity_domain, limit=1)
            self._check_artifact_identity(identity_existing, move, invoice_id, artifact.headers.file_sha256)
            if identity_existing:
                return identity_existing
            raise

    def _check_artifact_identity(self, attachment, move, invoice_id, sha256):
        """Refuse a fiscal file that is already saved for another document or issuance."""
        if attachment and (
            attachment.res_model != move._name
            or attachment.res_id != move.id
            or attachment.timbro_invoice_id != invoice_id
            or attachment.timbro_file_sha256 != sha256
        ):
            raise TimbroRefusal(
                "artifact_identity_conflict",
                self.env._("This fiscal file is already saved on another document"),
                retryable=False,
                action=self.env._("Check the attachment and the e-CF in Timbro before trying again."),
            )

    def _artifact_attachment_domain(self, invoice_id, sha256, kind):
        move = self.move_id
        domain = [
            ("company_id", "=", self.company_id.id),
            ("timbro_invoice_id", "=", invoice_id),
            ("res_model", "=", move._name),
            ("res_id", "=", move.id),
            ("timbro_file_kind", "=", kind),
            ("timbro_file_sha256", "=", sha256),
        ]
        return domain

    def _find_artifact_attachment(self, kind, sha256, invoice_id):
        Attachment = self.env["ir.attachment"].sudo()
        domain = self._artifact_attachment_domain(invoice_id, sha256, kind)
        return Attachment.search(domain, limit=1)

    def _process_claimed(self):
        self.ensure_one()
        with self.env.cr.savepoint():
            try:
                client = self._client()
                request = json.loads(self.payload_json)
                if self.timbro_invoice_id:
                    projection = client.invoices.retrieve(self.timbro_invoice_id)
                else:
                    projection = find_invoice(client, request["invoiceReference"])
                    if projection is None and self.replaces_invoice_id:
                        projection = client.invoices.replace(self.replaces_invoice_id, request)
                    elif projection is None:
                        projection = client.invoices.create(request)
                invoice_id = projection.get("id")
                normalized = normalize_projection(projection, request)
                invoice_id = invoice_id or self.timbro_invoice_id
                prepared = self._prepare_artifacts(client, invoice_id, normalized) if invoice_id else {}
                with self.move_id._send_only_when_ready():
                    normalized = self._apply_projection(projection)
                    status = normalized["status"]
                    invoice_id = invoice_id or self.timbro_invoice_id
                    artifact_failures = (
                        self._archive_artifacts(client, invoice_id, normalized, prepared=prepared) if invoice_id else []
                    )
                fiscal_terminal = status in {
                    "accepted",
                    "accepted_with_findings",
                    "rejected",
                    "authority_rejected",
                    "intervention_required",
                    "closed",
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
                healthy_wait = not blocked and all(code == "artifact_pending" for code, _message in artifact_failures)
                failure_count = 0 if healthy_wait or terminal else self.failure_count + 1
                settlement = {
                    "state": "blocked" if blocked else ("succeeded" if terminal else "retry"),
                    "next_attempt_at": fields.Datetime.now()
                    + (HEALTHY_WAIT if healthy_wait else retry_delay(failure_count)),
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
                            self.env._("The document was accepted, but its signed XML or PDF is not available.")
                            if artifact_unavailable
                            else None
                        )
                    ),
                    "lease_until": False,
                }
                if invoice_id and not self.timbro_invoice_id:
                    settlement["timbro_invoice_id"] = invoice_id
                self.with_context(timbro_internal_outbox=True).write(settlement)
                if status == "closed":
                    self.move_id._timbro_reissue_closed(invoice_id)
                if healthy_wait and not terminal:
                    self.env.ref("l10n_do_timbro.ir_cron_timbro_outbox_drain")._trigger(
                        at=settlement["next_attempt_at"]
                    )
            except TimbroError as error:
                if isinstance(error, AuthenticationError):
                    self.company_id._timbro_mark_revoked()
                    error = self.company_id._timbro_connection_hold(self.company_id._timbro_invoicing_blocker())
                self._write_error(error, blocked=not recoverable(error))
            except DatabaseError:
                raise
            except Exception:
                _logger.exception("Unexpected Timbro outbox failure for row %s", self.id)
                self._write_worker_failure()

    def _write_worker_failure(self):
        self._write_error(
            TimbroRefusal(
                "worker_failure",
                self.env._("Something went wrong while sending the document to Timbro"),
                retryable=True,
                action=self.env._("We will try again automatically. If it keeps happening, check the Odoo server log."),
            )
        )

    @api.model
    def _claim_next(self, company_ids):
        self.env.flush_all()
        now = fields.Datetime.now()
        self.env.cr.execute(
            f"""UPDATE {self._table}
                SET state = 'processing', lease_until = %s
              WHERE id = (
                SELECT id FROM {self._table}
                 WHERE company_id = ANY(%s)
                   AND ((state IN ('pending', 'retry') AND next_attempt_at <= %s)
                     OR (state = 'processing' AND lease_until IS NOT NULL AND lease_until <= %s))
                 ORDER BY next_attempt_at, id
                 FOR UPDATE SKIP LOCKED LIMIT 1
              )
            RETURNING id""",
            (now + timedelta(minutes=5), company_ids, now, now),
        )
        claimed = self.env.cr.fetchone()
        self.invalidate_model()
        return self.browse(claimed[0]) if claimed else self.browse()

    @api.model
    def _wait_for_next_due(self, company_ids, wait_until):
        """Sleep until the next document Timbro is still working on is due, if that is within a healthy wait."""
        now = fields.Datetime.now()
        soonest = self.search(
            [
                ("company_id", "in", company_ids),
                ("state", "in", ("pending", "retry")),
                ("next_attempt_at", "<=", now + HEALTHY_WAIT),
            ],
            order="next_attempt_at",
            limit=1,
        ).next_attempt_at
        if not soonest or soonest > wait_until or not self.env["ir.cron"]._commit_progress():
            return False
        time.sleep(max((soonest - now).total_seconds(), 0))
        return True

    @api.model
    def _cron_drain(self, limit=20):
        """Claim and commit before every HTTP call; posting never calls this."""
        self = self.sudo()  # noqa: PLW0642 - draining is system work, whoever triggers it
        integrations = self.env["timbro.integration"].search([("state", "=", "connected")])
        sendable = [
            integration.company_id.id
            for integration in integrations
            if not integration.company_id._timbro_invoicing_blocker()
        ]
        if not sendable:
            return True
        wait_until = fields.Datetime.now() + DRAIN_WAIT_LIMIT
        for _index in range(limit):
            row = self._claim_next(sendable)
            if not row and not self._wait_for_next_due(sendable, wait_until):
                break
            if not row:
                continue
            self.env["ir.cron"]._commit_progress()
            try:
                row._process_claimed()
            except DatabaseError as error:
                # The attempt left the transaction unusable; record its outcome on fresh data.
                self.env.cr.rollback()
                if concurrent_update(error):
                    # Another transaction changed the same sale or invoice, such as a register closing: retry now.
                    row.with_context(timbro_internal_outbox=True).write(
                        {"state": "retry", "next_attempt_at": fields.Datetime.now(), "lease_until": False}
                    )
                else:
                    _logger.exception("Unexpected Timbro outbox failure for row %s", row.id)
                    row._write_worker_failure()
            if not self.env["ir.cron"]._commit_progress(1):
                break
        return True

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import json
import uuid
from datetime import timedelta

from odoo import api, fields, models

from .client import TimbroClient, TimbroHttpError
from .projection import normalize_projection
from .retry import idempotency_key, retry_delay


class TimbroOutbox(models.Model):
    _name = "l10n_do_timbro.outbox"
    _description = "Timbro fiscal operation outbox"
    _order = "next_attempt_at, id"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="cascade")
    move_id = fields.Many2one("account.move", required=True, index=True, ondelete="cascade", check_company=True)
    source_record_id = fields.Char(required=True, index=True, readonly=True)
    source_revision = fields.Integer(required=True, readonly=True)
    payload_json = fields.Text(required=True, readonly=True)
    idempotency_key = fields.Char(required=True, readonly=True, index=True)
    operation_id = fields.Char(readonly=True, index=True)
    state = fields.Selection(
        [("pending", "Pending"), ("processing", "Processing"), ("retry", "Retry"),
         ("succeeded", "Succeeded"), ("blocked", "Blocked")],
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

    _source_revision_company_unique = models.Constraint(
        "unique(company_id, source_record_id, source_revision)",
        "A source revision can only be queued once per company.",
    )
    _idempotency_company_unique = models.Constraint(
        "unique(company_id, idempotency_key)",
        "An idempotency key can only be used once per company.",
    )

    @api.model
    def create_from_move(self, move, request):
        source_record_id = request["source_record_id"]
        revision = request["source_revision"]
        existing = self.search([
            ("company_id", "=", move.company_id.id),
            ("source_record_id", "=", source_record_id),
            ("source_revision", "=", revision),
        ], limit=1)
        if existing:
            return existing
        return self.create({
            "company_id": move.company_id.id,
            "move_id": move.id,
            "source_record_id": source_record_id,
            "source_revision": revision,
            "payload_json": json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            "idempotency_key": idempotency_key(move.id, revision),
        })

    def _client(self):
        self.ensure_one()
        company = self.company_id
        return TimbroClient(company.timbro_origin, company._timbro_source_credential())

    def _write_error(self, error, *, blocked=False):
        self.write({
            "state": "blocked" if blocked else "retry",
            "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count),
            "last_error_code": error.code,
            "last_error_message": f"{error}. Action: {error.action}",
            "lease_until": False,
            "lease_token": False,
        })

    def _apply_projection(self, projection):
        move = self.move_id
        normalized = normalize_projection(projection)
        status = normalized["status"]
        fiscal_number = normalized["fiscal_number"]
        values = {"timbro_operation_status": status, "timbro_last_attempt_at": fields.Datetime.now()}
        if fiscal_number:
            values["timbro_fiscal_number"] = fiscal_number
        diagnostics = projection.get("diagnostics") or []
        if diagnostics:
            first = diagnostics[0] if isinstance(diagnostics[0], dict) else {}
            values.update({"timbro_last_error_code": first.get("code"), "timbro_last_error_message": first.get("message")})
        if projection.get("signed_document"):
            values.update({"timbro_signed_document_status": "ready" if normalized["signed_status"] == "ready" else "pending", "timbro_signed_document_sha256": normalized["signed_sha256"]})
        if projection.get("printed_representation"):
            values.update({
                "timbro_printed_representation_status": "ready" if normalized["printed_status"] == "ready" else "pending",
                "timbro_printed_representation_sha256": normalized["printed_sha256"],
                "timbro_printed_representation_profile": normalized["printed_profile"],
                "timbro_printed_representation_size": normalized["printed_byte_length"],
                "timbro_printed_representation_page_count": normalized["printed_page_count"],
            })
        move.write(values)
        return status

    def _process_claimed(self):
        self.ensure_one()
        try:
            client = self._client()
            if self.operation_id:
                projection = client.get(self.operation_id)
            else:
                projection = client.issue(json.loads(self.payload_json), self.idempotency_key)
            operation_id = projection.get("operation_id") or projection.get("id")
            if operation_id and not self.operation_id:
                self.write({"operation_id": operation_id, "submitted_at": fields.Datetime.now()})
            status = self._apply_projection(projection)
            terminal = status in {"accepted", "accepted_with_findings", "rejected", "blocked"}
            self.write({"state": "succeeded" if terminal else "retry", "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count), "completed_at": fields.Datetime.now() if terminal else False, "lease_until": False, "lease_token": False})
        except TimbroHttpError as error:
            self._write_error(error, blocked=not error.retryable)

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

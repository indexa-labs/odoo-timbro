# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging
import uuid
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .client import TimbroHttpError
from .outbox import LeaseLost
from .retry import retry_delay


_logger = logging.getLogger(__name__)
_INTERNAL = "l10n_do_timbro_received_internal"


class TimbroReceivedResponseOutbox(models.Model):
    _name = "l10n_do_timbro.received_response_outbox"
    _description = "Bandeja de salida de respuestas comerciales de documentos recibidos de Timbro"
    _order = "next_attempt_at, id"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="cascade")
    source_connection_id = fields.Char(required=True, readonly=True, copy=False, index=True)
    received_document_id = fields.Many2one(
        "l10n_do_timbro.received_document", required=True, index=True, ondelete="restrict", check_company=True
    )
    decision = fields.Selection([("accepted", "Aceptado"), ("rejected", "Rechazado")], required=True, readonly=True)
    motive = fields.Char(readonly=True)
    state = fields.Selection(
        [("pending", "Pendiente"), ("processing", "Procesando"), ("retry", "Reintentando"),
         ("succeeded", "Enviado"), ("blocked", "Requiere atención")],
        required=True,
        default="pending",
        readonly=True,
        index=True,
    )
    attempt_count = fields.Integer(default=0, readonly=True)
    next_attempt_at = fields.Datetime(default=fields.Datetime.now, readonly=True, index=True)
    lease_until = fields.Datetime(readonly=True)
    lease_token = fields.Char(readonly=True)
    last_error_code = fields.Char(readonly=True)
    last_error_message = fields.Text(readonly=True)
    completed_at = fields.Datetime(readonly=True)

    _document_unique = models.Constraint(
        "unique(company_id, received_document_id)",
        "A received document can have only one commercial response",
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get(_INTERNAL):
            raise AccessError(_("Commercial response outbox rows are created only by the connector"))
        return super().create(vals_list)

    def write(self, values):
        if not self.env.su or not self.env.context.get(_INTERNAL):
            raise AccessError(_("Commercial response outbox rows are managed by the connector"))
        return super().write(values)

    def unlink(self):
        raise AccessError(_("Commercial response outbox rows are retained for audit"))

    def _retry_blocked(self):
        self.ensure_one()
        if self.state != "blocked":
            raise UserError(_("Only a blocked commercial response can be retried manually"))
        if self.last_error_code and (
            self.last_error_code.endswith("_conflict")
            or self.last_error_code == "received_document_source_connection_changed"
        ):
            raise UserError(_(
                "This commercial response conflicts with retained fiscal identity and cannot be resubmitted"
            ))
        try:
            self.received_document_id._lock_current_source_connection()
        except TimbroHttpError as error:
            raise UserError(_("%(message)s. %(action)s", message=str(error), action=error.action)) from error
        self.sudo().with_context(**{_INTERNAL: True}).write({
            "state": "pending",
            "next_attempt_at": fields.Datetime.now(),
            "lease_until": False,
            "lease_token": False,
            "last_error_code": False,
            "last_error_message": False,
        })

    @api.model
    def _create_for_document(self, document, decision, motive):
        existing = self.sudo().search([("received_document_id", "=", document.id)], limit=1)
        if existing:
            if existing.decision != decision or (existing.motive or False) != (motive or False):
                raise UserError(_("A different commercial response is already queued"))
            return existing
        return self.sudo().with_context(**{_INTERNAL: True}).create({
            "company_id": document.company_id.id,
            "source_connection_id": document.source_connection_id,
            "received_document_id": document.id,
            "decision": decision,
            "motive": motive or False,
        })

    @api.model
    def _claim(self):
        now = fields.Datetime.now()
        token = str(uuid.uuid4())
        self.env.cr.execute(
            f"""UPDATE {self._table}
                   SET state = 'processing', attempt_count = attempt_count + 1,
                       lease_token = %s, lease_until = %s
                 WHERE id = (
                   SELECT response.id FROM {self._table} response
                     JOIN res_company company ON company.id = response.company_id
                     JOIN l10n_do_timbro_received_document received
                       ON received.id = response.received_document_id
                    WHERE company.timbro_connection_state = 'connected'
                      AND received.environment = company.timbro_environment
                      AND response.source_connection_id = company.timbro_source_connection_id
                      AND received.source_connection_id = response.source_connection_id
                      AND ((response.state IN ('pending', 'retry') AND response.next_attempt_at <= %s)
                        OR (response.state = 'processing'
                            AND response.lease_until IS NOT NULL AND response.lease_until <= %s))
                    ORDER BY response.next_attempt_at, response.id
                    FOR UPDATE OF response SKIP LOCKED LIMIT 1
                 )
             RETURNING id""",
            (token, now + timedelta(minutes=5), now, now),
        )
        row = self.env.cr.fetchone()
        if not row:
            return self.browse()
        self.env.cr.commit()
        record = self.browse(row[0])
        record.invalidate_recordset()
        return record

    def _fenced_write(self, token, values):
        values = {key: (None if value is False else value) for key, value in values.items()}
        self.env.cr.execute(
            f"UPDATE {self._table} SET {', '.join(f'{key} = %s' for key in values)} "
            "WHERE id = %s AND state = 'processing' AND lease_token = %s AND lease_until > %s",
            (*values.values(), self.id, token, fields.Datetime.now()),
        )
        if self.env.cr.rowcount != 1:
            raise LeaseLost("The commercial-response outbox lease was lost")
        self.invalidate_recordset(list(values))

    def _process_claimed(self, client=None):
        self.ensure_one()
        token = self.lease_token
        try:
            with self.env.cr.savepoint():
                document = self.received_document_id
                document._lock_current_source_connection()
                client = client or document._client_for_company(self.company_id)
                resource = client.respond_to_received_document(
                    document.fiscal_reception_id, self.decision, self.motive or None
                )
                values = document._summary_values(self.company_id, resource.get("summary") or {})
                document._assert_summary_identity(values)
                if values["response_status"] != self.decision:
                    raise TimbroHttpError(
                        "commercial_response_projection_mismatch",
                        "Timbro did not return the queued commercial decision",
                        retryable=True,
                        action="Retry the commercial response",
                    )
                self.env.cr.execute(
                    f"""SELECT id FROM {self._table}
                         WHERE id = %s AND state = 'processing' AND lease_token = %s
                           AND lease_until > %s
                         FOR UPDATE""",
                    (self.id, token, fields.Datetime.now()),
                )
                if not self.env.cr.fetchone():
                    raise LeaseLost("The commercial-response outbox lease was lost")
                document.sudo().with_context(**{_INTERNAL: True}).write(
                    document._response_projection_values(values)
                )
                self._fenced_write(token, {
                    "state": "succeeded",
                    "next_attempt_at": False,
                    "lease_token": False,
                    "lease_until": False,
                    "last_error_code": False,
                    "last_error_message": False,
                    "completed_at": fields.Datetime.now(),
                })
        except TimbroHttpError as error:
            try:
                self._fenced_write(token, {
                    "state": "retry" if error.retryable else "blocked",
                    "next_attempt_at": (
                        fields.Datetime.now() + retry_delay(self.attempt_count)
                        if error.retryable
                        else False
                    ),
                    "lease_token": False,
                    "lease_until": False,
                    "last_error_code": error.code,
                    "last_error_message": str(error),
                })
            except LeaseLost:
                return
        except LeaseLost:
            return
        except Exception:
            _logger.exception("Unexpected commercial-response failure for outbox %s", self.id)
            try:
                self._fenced_write(token, {
                    "state": "retry",
                    "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count),
                    "lease_token": False,
                    "lease_until": False,
                    "last_error_code": "commercial_response_worker_failure",
                    "last_error_message": _("Review the Odoo server log; submission will retry"),
                })
            except LeaseLost:
                return

    @api.model
    def _cron_drain(self, limit=20):
        for _index in range(limit):
            record = self._claim()
            if not record:
                break
            record._process_claimed()
            self.env.cr.commit()
        return True

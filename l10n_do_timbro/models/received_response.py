# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging
import uuid
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from timbro_invoices import TimbroError

from .client import TimbroRefusal, error_text, recoverable
from .outbox import LeaseLost
from .retry import retry_delay

_logger = logging.getLogger(__name__)
_INTERNAL = "l10n_do_timbro_received_internal"


class TimbroReceivedResponseOutbox(models.Model):
    _name = "l10n_do_timbro.received_response_outbox"
    _description = "Respuesta comercial por enviar"
    _order = "next_attempt_at, id"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="cascade")
    source_connection_id = fields.Char(required=True, readonly=True, copy=False, index=True)
    received_document_id = fields.Many2one(
        "l10n_do_timbro.received_document",
        string="Comprobante recibido",
        required=True,
        index=True,
        ondelete="restrict",
        check_company=True,
    )
    decision = fields.Selection(
        [("accepted", "Aceptado"), ("rejected", "Rechazado")], string="Decisión", required=True, readonly=True
    )
    motive = fields.Char(string="Motivo", readonly=True)
    state = fields.Selection(
        [
            ("pending", "Pendiente"),
            ("processing", "Procesando"),
            ("retry", "Esperando otro intento"),
            ("succeeded", "Enviado"),
            ("blocked", "Requiere atención"),
        ],
        string="Estado",
        required=True,
        default="pending",
        readonly=True,
        index=True,
    )
    attempt_count = fields.Integer(string="Intentos", default=0, readonly=True)
    next_attempt_at = fields.Datetime(string="Próximo intento", default=fields.Datetime.now, readonly=True, index=True)
    lease_until = fields.Datetime(readonly=True)
    lease_token = fields.Char(readonly=True)
    last_error_code = fields.Char(string="Código del último problema", readonly=True)
    last_error_message = fields.Text(string="Último problema", readonly=True)
    completed_at = fields.Datetime(string="Enviada", readonly=True)

    _document_unique = models.Constraint(
        "unique(company_id, received_document_id)",
        "Un comprobante recibido tiene una sola respuesta comercial.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get(_INTERNAL):
            raise AccessError(self.env._("Las respuestas por enviar las crea solo la conexión con Timbro."))
        self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro")
        return super().create(vals_list)

    def write(self, values):
        if not self.env.su or not self.env.context.get(_INTERNAL):
            raise AccessError(self.env._("Las respuestas por enviar las actualiza solo la conexión con Timbro."))
        return super().write(values)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_retained_response(self):
        raise AccessError(self.env._("Las respuestas comerciales se conservan para auditoría y no se pueden borrar."))

    def _retry_blocked(self):
        self.ensure_one()
        if self.state != "blocked":
            raise UserError(self.env._("Solo puedes intentar otra vez una respuesta que requiere atención."))
        if self.last_error_code and (
            self.last_error_code.endswith("_conflict")
            or self.last_error_code == "received_document_source_connection_changed"
        ):
            raise UserError(
                self.env._(
                    "Esta respuesta pertenece a otra conexión o a otro comprobante y no se puede enviar otra vez."
                )
            )
        try:
            self.received_document_id._lock_current_source_connection()
        except TimbroError as error:
            raise UserError(error_text(error, self.env)) from error
        self.sudo().with_context(**{_INTERNAL: True}).write(
            {
                "state": "pending",
                "next_attempt_at": fields.Datetime.now(),
                "lease_until": False,
                "lease_token": False,
                "last_error_code": False,
                "last_error_message": False,
            }
        )

    @api.model
    def _create_for_document(self, document, decision, motive):
        existing = self.sudo().search([("received_document_id", "=", document.id)], limit=1)
        if existing:
            if existing.decision != decision or (existing.motive or False) != (motive or False):
                raise UserError(self.env._("Ya hay otra respuesta por enviar para este comprobante."))
            return existing
        return (
            self.sudo()
            .with_context(**{_INTERNAL: True})
            .create(
                {
                    "company_id": document.company_id.id,
                    "source_connection_id": document.source_connection_id,
                    "received_document_id": document.id,
                    "decision": decision,
                    "motive": motive or False,
                }
            )
        )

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
                response = (
                    {"decision": self.decision, "motive": self.motive} if self.motive else {"decision": self.decision}
                )
                resource = client.received_documents.respond(document.fiscal_reception_id, response)
                values = document._summary_values(self.company_id, resource)
                document._assert_summary_identity(values)
                if values["response_status"] != self.decision:
                    raise TimbroRefusal(
                        "commercial_response_projection_mismatch",
                        "Timbro no confirmó la decisión enviada",
                        retryable=True,
                        action="Lo intentaremos otra vez automáticamente.",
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
                document.sudo().with_context(**{_INTERNAL: True}).write(document._response_projection_values(values))
                self._fenced_write(
                    token,
                    {
                        "state": "succeeded",
                        "next_attempt_at": False,
                        "lease_token": False,
                        "lease_until": False,
                        "last_error_code": False,
                        "last_error_message": False,
                        "completed_at": fields.Datetime.now(),
                    },
                )
        except TimbroError as error:
            try:
                self._fenced_write(
                    token,
                    {
                        "state": "retry" if recoverable(error) else "blocked",
                        "next_attempt_at": (
                            fields.Datetime.now() + retry_delay(self.attempt_count) if recoverable(error) else False
                        ),
                        "lease_token": False,
                        "lease_until": False,
                        "last_error_code": error.code,
                        "last_error_message": error_text(error, self.env),
                    },
                )
            except LeaseLost:
                return
        except LeaseLost:
            return
        except Exception:
            _logger.exception("Unexpected commercial-response failure for outbox %s", self.id)
            try:
                self._fenced_write(
                    token,
                    {
                        "state": "retry",
                        "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count),
                        "lease_token": False,
                        "lease_until": False,
                        "last_error_code": "commercial_response_worker_failure",
                        "last_error_message": self.env._(
                            "Algo falló al enviar la respuesta; lo intentaremos otra vez automáticamente."
                        ),
                    },
                )
            except LeaseLost:
                return

    @api.model
    def _cron_drain(self, limit=20):
        for _index in range(limit):
            record = self._claim()
            if not record:
                break
            self.env["ir.cron"]._commit_progress()
            record._process_claimed()
            if not self.env["ir.cron"]._commit_progress(1):
                break
        return True

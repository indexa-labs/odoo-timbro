# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import base64
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from psycopg2 import IntegrityError

from .client import TimbroClient, TimbroHttpError
from .outbox import LeaseLost
from .received_xml import ReceivedXmlError, parse_received_ecf
from .retry import retry_delay


_logger = logging.getLogger(__name__)
_INTERNAL = "l10n_do_timbro_received_internal"
_DOCUMENT_TYPES = ("31", "32", "33", "34", "41", "43", "44", "45", "46", "47")
_VENDOR_BILL_MOVE_TYPES = {
    "31": "in_invoice",
    "32": "in_invoice",
    "33": "in_invoice",
    "34": "in_refund",
    "44": "in_invoice",
    "45": "in_invoice",
}
_RECEPTION_STATES = ("received", "not_received")
_RESPONSE_STATES = ("not_reviewable", "pending", "accepted", "rejected")
_SUBMISSION_STATES = (
    "pending",
    "in_flight",
    "submitted",
    "dgii_rejected",
    "submission_refused",
    "signing_refused",
    "construction_refused",
    "authentication_failed",
    "unavailable",
    "outcome_unknown",
)
_XML_10_FORBIDDEN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _digits(value: object) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _utc_naive(value: object) -> datetime:
    raw = str(value or "")
    if "T" not in raw or not (raw.endswith("Z") or re.search(r"[+-][0-9]{2}:[0-9]{2}$", raw)):
        raise TimbroHttpError(
            "received_document_response_invalid",
            "Timbro returned a received-document timestamp without an explicit timezone",
            retryable=True,
            action="Retry received-document synchronization",
        )
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise TimbroHttpError(
            "received_document_response_invalid",
            "Timbro returned an invalid received-document timestamp",
            retryable=True,
            action="Retry received-document synchronization",
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


class TimbroReceivedDocument(models.Model):
    _name = "l10n_do_timbro.received_document"
    _description = "Documento fiscal electrónico recibido de Timbro"
    _order = "received_at desc, id desc"
    _rec_name = "fiscal_number"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="cascade")
    source_connection_id = fields.Char(
        string="Conexión de origen de Timbro",
        required=True,
        readonly=True,
        copy=False,
        index=True,
    )
    fiscal_reception_id = fields.Char(required=True, readonly=True, copy=False, index=True)
    environment = fields.Selection(
        [("sandbox", "Pruebas"), ("certification", "Certificación"), ("production", "Producción")],
        required=True,
        readonly=True,
        copy=False,
    )
    fiscal_number = fields.Char(string="e-NCF", required=True, readonly=True, copy=False, index=True)
    document_type = fields.Selection(
        [(code, f"E{code}") for code in _DOCUMENT_TYPES],
        string="Tipo de e-CF",
        readonly=True,
        copy=False,
    )
    reception_state = fields.Selection(
        [("received", "Recibido"), ("not_received", "No recibido")],
        required=True,
        readonly=True,
        copy=False,
    )
    not_received_reason = fields.Char(readonly=True, copy=False)
    received_at = fields.Datetime(required=True, readonly=True, copy=False, index=True)
    issuer_tax_id = fields.Char(string="RNC del emisor", required=True, readonly=True, copy=False, index=True)
    issuer_name = fields.Char(string="Emisor", readonly=True, copy=False)
    buyer_tax_id = fields.Char(string="RNC del comprador", required=True, readonly=True, copy=False)
    buyer_name = fields.Char(string="Comprador", readonly=True, copy=False)
    partner_id = fields.Many2one(
        "res.partner",
        string="Proveedor",
        check_company=True,
        domain="['|', ('company_id', '=', False), ('company_id', '=', company_id)]",
    )

    response_status = fields.Selection(
        [
            ("not_reviewable", "No admite respuesta"),
            ("pending", "Pendiente de decisión"),
            ("accepted", "Aceptado"),
            ("rejected", "Rechazado"),
        ],
        required=True,
        readonly=True,
        copy=False,
    )
    response_submission_state = fields.Selection(
        [
            ("pending", "Pendiente"),
            ("in_flight", "Enviando"),
            ("submitted", "Enviado"),
            ("dgii_rejected", "Rechazado por DGII"),
            ("submission_refused", "Envío rechazado"),
            ("signing_refused", "Firma rechazada"),
            ("construction_refused", "Construcción rechazada"),
            ("authentication_failed", "Autenticación fallida"),
            ("unavailable", "Servicio no disponible"),
            ("outcome_unknown", "Resultado desconocido"),
        ],
        readonly=True,
        copy=False,
    )
    response_recorded_at = fields.Datetime(readonly=True, copy=False)
    response_motive = fields.Char(readonly=True, copy=False)
    response_motive_draft = fields.Char(
        string="Motivo de rechazo",
        size=250,
        copy=False,
        help="Obligatorio para rechazar; se envía exactamente una vez como decisión comercial",
    )

    hydration_state = fields.Selection(
        [
            ("metadata_pending", "Esperando metadatos"),
            ("artifact_pending", "Esperando XML"),
            ("processing", "Procesando"),
            ("retry", "Reintentando"),
            ("ready", "Listo para revisar"),
            ("action_required", "Requiere atención"),
        ],
        required=True,
        default="metadata_pending",
        readonly=True,
        copy=False,
        index=True,
    )
    hydration_resume_state = fields.Selection(
        [("metadata_pending", "Metadatos"), ("artifact_pending", "XML")],
        readonly=True,
        copy=False,
    )
    attempt_count = fields.Integer(default=0, readonly=True, copy=False)
    next_attempt_at = fields.Datetime(default=fields.Datetime.now, readonly=True, copy=False, index=True)
    lease_token = fields.Char(readonly=True, copy=False)
    lease_until = fields.Datetime(readonly=True, copy=False)
    last_error_code = fields.Char(readonly=True, copy=False)
    last_error_message = fields.Text(readonly=True, copy=False)

    expected_xml_sha256 = fields.Char(readonly=True, copy=False)
    xml_sha256 = fields.Char(readonly=True, copy=False)
    xml_attachment_id = fields.Many2one("ir.attachment", readonly=True, copy=False, ondelete="restrict")
    parsed_snapshot_json = fields.Text(readonly=True, copy=False)
    issued_on = fields.Date(string="Fecha de emisión", readonly=True, copy=False)
    signed_at = fields.Datetime(string="Fecha de firma", readonly=True, copy=False)
    currency_id = fields.Many2one("res.currency", readonly=True, copy=False)
    is_foreign_currency = fields.Boolean(compute="_compute_is_foreign_currency")
    exchange_rate_text = fields.Char(readonly=True, copy=False)
    tax_included = fields.Boolean(readonly=True, copy=False)
    purchase_order_number = fields.Char(readonly=True, copy=False)
    modified_fiscal_number = fields.Char(readonly=True, copy=False)
    modification_code = fields.Char(readonly=True, copy=False)
    total_amount_text = fields.Char(readonly=True, copy=False)
    taxable_amount_text = fields.Char(readonly=True, copy=False)
    exempt_amount_text = fields.Char(readonly=True, copy=False)
    itbis_amount_text = fields.Char(readonly=True, copy=False)
    additional_tax_amount_text = fields.Char(readonly=True, copy=False)
    generic_additional_tax_amount_text = fields.Char(readonly=True, copy=False)
    legal_tip_amount_text = fields.Char(string="Propina legal", readonly=True, copy=False)
    itbis_withheld_text = fields.Char(readonly=True, copy=False)
    isr_withheld_text = fields.Char(readonly=True, copy=False)
    amount_total = fields.Monetary(currency_field="currency_id", readonly=True, copy=False)
    dop_total_amount_text = fields.Char(string="Total fiscal en DOP", readonly=True, copy=False)
    dop_taxable_amount_text = fields.Char(string="Gravado fiscal en DOP", readonly=True, copy=False)
    dop_exempt_amount_text = fields.Char(string="Exento fiscal en DOP", readonly=True, copy=False)
    dop_itbis_amount_text = fields.Char(string="ITBIS fiscal en DOP", readonly=True, copy=False)
    dop_additional_tax_amount_text = fields.Char(
        string="Impuestos adicionales en DOP", readonly=True, copy=False
    )
    dop_generic_additional_tax_amount_text = fields.Char(
        string="Impuestos adicionales genéricos en DOP", readonly=True, copy=False
    )
    dop_legal_tip_amount_text = fields.Char(string="Propina legal en DOP", readonly=True, copy=False)
    line_ids = fields.One2many(
        "l10n_do_timbro.received_document_line",
        "received_document_id",
        string="Líneas",
        copy=False,
    )
    vendor_bill_ids = fields.One2many(
        "account.move",
        "timbro_received_document_id",
        string="Facturas de proveedor",
        readonly=True,
    )
    vendor_bill_id = fields.Many2one(
        "account.move",
        string="Factura de proveedor",
        compute="_compute_vendor_bill_id",
    )
    response_outbox_id = fields.Many2one(
        "l10n_do_timbro.received_response_outbox",
        readonly=True,
        copy=False,
    )
    response_delivery_state = fields.Selection(
        related="response_outbox_id.state",
        string="Entrega de respuesta",
    )
    response_delivery_error = fields.Text(
        related="response_outbox_id.last_error_message",
        string="Error de entrega de respuesta",
    )

    _reception_company_unique = models.Constraint(
        "unique(company_id, environment, fiscal_reception_id)",
        "A received Timbro document can be stored only once per company and environment",
    )
    _fiscal_number_company_unique = models.Constraint(
        "unique(company_id, environment, fiscal_number)",
        "A received e-NCF can be stored only once per company and environment",
    )

    _projected_fields = {
        "company_id", "source_connection_id", "fiscal_reception_id", "environment",
        "fiscal_number", "document_type",
        "reception_state", "not_received_reason", "received_at", "issuer_tax_id", "issuer_name",
        "buyer_tax_id", "buyer_name", "response_status", "response_submission_state",
        "response_recorded_at", "response_motive", "hydration_state", "hydration_resume_state",
        "attempt_count", "next_attempt_at", "lease_token", "lease_until", "last_error_code",
        "last_error_message", "expected_xml_sha256", "xml_sha256", "xml_attachment_id",
        "parsed_snapshot_json", "issued_on", "signed_at", "currency_id", "exchange_rate_text",
        "tax_included", "purchase_order_number", "modified_fiscal_number", "modification_code",
        "total_amount_text", "taxable_amount_text", "exempt_amount_text", "itbis_amount_text",
        "additional_tax_amount_text", "itbis_withheld_text", "isr_withheld_text", "amount_total",
        "dop_total_amount_text", "dop_taxable_amount_text", "dop_exempt_amount_text",
        "dop_itbis_amount_text", "dop_additional_tax_amount_text",
        "line_ids", "response_outbox_id",
    }

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get(_INTERNAL):
            raise AccessError(_("Received Timbro documents are created only by synchronization"))
        return super().create(vals_list)

    def write(self, values):
        if self._projected_fields.intersection(values) and (
            not self.env.su or not self.env.context.get(_INTERNAL)
        ):
            raise AccessError(_("Received Timbro document facts are managed by the connector"))
        if "partner_id" in values:
            locked = self.filtered("vendor_bill_id")
            if locked:
                raise UserError(_("The received document mapping cannot change after creating its vendor bill"))
        return super().write(values)

    @api.depends("vendor_bill_ids")
    def _compute_vendor_bill_id(self):
        for record in self:
            record.vendor_bill_id = record.vendor_bill_ids[:1]

    @api.depends("currency_id")
    def _compute_is_foreign_currency(self):
        for record in self:
            record.is_foreign_currency = bool(record.currency_id and record.currency_id.name != "DOP")

    def unlink(self):
        raise AccessError(_("Received Timbro documents are retained for audit"))

    @api.model
    def _client_for_company(self, company):
        return TimbroClient(company.timbro_origin, company._timbro_source_credential())

    def _lock_current_source_connection(self):
        self.ensure_one()
        self.env.cr.execute(
            """SELECT timbro_source_connection_id, timbro_environment, timbro_connection_state
                 FROM res_company
                WHERE id = %s
                FOR SHARE""",
            (self.company_id.id,),
        )
        row = self.env.cr.fetchone()
        if not row or row != (self.source_connection_id, self.environment, "connected"):
            raise TimbroHttpError(
                "received_document_source_connection_changed",
                "This received document belongs to a replaced Timbro connection",
                retryable=False,
                action="Review the retained document and synchronize it through the current connection",
            )

    @api.model
    def _summary_values(self, company, summary: dict) -> dict:
        try:
            source_connection_id = str(uuid.UUID(str(company.timbro_source_connection_id)))
            reception_id = str(uuid.UUID(str(summary["fiscal_reception_id"])))
            environment = str(summary["environment"])
            fiscal_number = str(summary["e_ncf"])
            state = str(summary["state"])
            issuer_tax_id = _digits(summary["rnc_emisor"])
            buyer_tax_id = _digits(summary["rnc_comprador"])
            received_at = _utc_naive(summary["received_at"])
            response = summary["commercial_response"]
            response_status = str(response["status"])
        except (KeyError, TypeError, ValueError) as exc:
            raise TimbroHttpError(
                "received_document_response_invalid",
                "Timbro returned an incomplete received-document summary",
                retryable=True,
                action="Retry received-document synchronization",
            ) from exc
        if (
            environment != company.timbro_environment
            or state not in _RECEPTION_STATES
            or response_status not in _RESPONSE_STATES
            or not re.fullmatch(r"E(?:31|32|33|34|41|43|44|45|46|47)[0-9]{10}", fiscal_number)
            or len(issuer_tax_id) not in (9, 11)
            or buyer_tax_id != _digits(company.vat)
        ):
            raise TimbroHttpError(
                "received_document_scope_invalid",
                "Timbro returned a received document outside the connected company scope",
                retryable=False,
                action="Inspect the connected issuer and environment before retrying",
            )
        submission_state = response.get("submission_state")
        recorded_at = response.get("recorded_at")
        motive = response.get("motive")
        response_shape_valid = (
            (
                response_status in {"pending", "not_reviewable"}
                and submission_state is None
                and not recorded_at
                and not motive
            )
            or (
                response_status == "accepted"
                and submission_state in _SUBMISSION_STATES
                and bool(recorded_at)
                and not motive
            )
            or (
                response_status == "rejected"
                and submission_state in _SUBMISSION_STATES
                and bool(recorded_at)
                and isinstance(motive, str)
                and bool(motive.strip())
                and len(motive) <= 250
            )
        )
        if (
            not response_shape_valid
            or (state == "received" and response_status == "not_reviewable")
            or (state == "not_received" and response_status != "not_reviewable")
        ):
            raise TimbroHttpError(
                "received_document_response_invalid",
                "Timbro returned an invalid commercial-response projection",
                retryable=True,
                action="Retry received-document synchronization",
            )
        return {
            "company_id": company.id,
            "source_connection_id": source_connection_id,
            "fiscal_reception_id": reception_id,
            "environment": environment,
            "fiscal_number": fiscal_number,
            "document_type": fiscal_number[1:3],
            "reception_state": state,
            "received_at": received_at,
            "issuer_tax_id": issuer_tax_id,
            "buyer_tax_id": buyer_tax_id,
            "response_status": response_status,
            "response_submission_state": submission_state,
            "response_recorded_at": _utc_naive(recorded_at) if recorded_at else False,
            "response_motive": motive or False,
        }

    @api.model
    def _upsert_summary(self, company, summary):
        values = self._summary_values(company, summary)
        record = self.sudo().search([
            ("company_id", "=", company.id),
            ("environment", "=", values["environment"]),
            ("fiscal_reception_id", "=", values["fiscal_reception_id"]),
        ], limit=1)
        if record:
            record._assert_summary_identity(values)
            record.with_context(**{_INTERNAL: True}).write({
                key: value for key, value in values.items() if key not in {"company_id", "fiscal_reception_id"}
            })
            return record
        record = self.sudo().with_context(**{_INTERNAL: True}).create(values)
        record._match_partner()
        return record

    def _assert_summary_identity(self, values):
        self.ensure_one()
        immutable_fields = (
            "company_id",
            "source_connection_id",
            "fiscal_reception_id",
            "environment",
            "fiscal_number",
            "reception_state",
            "received_at",
            "issuer_tax_id",
            "buyer_tax_id",
        )
        if any(
            (self[field_name].id if field_name == "company_id" else self[field_name])
            != values[field_name]
            for field_name in immutable_fields
        ):
            raise TimbroHttpError(
                "received_document_identity_conflict",
                "Timbro changed immutable received-document identity facts",
                retryable=False,
                action="Inspect the received document before continuing",
            )

    @api.model
    def _response_projection_values(self, values):
        return {
            key: values[key]
            for key in (
                "response_status",
                "response_submission_state",
                "response_recorded_at",
                "response_motive",
            )
        }

    @api.model
    def _sync_company_page(self, company, client=None):
        self.env.cr.execute("SELECT id FROM res_company WHERE id = %s FOR UPDATE", (company.id,))
        company.invalidate_recordset([
            "timbro_source_connection_id",
            "timbro_environment",
            "timbro_received_sync_source_connection_id",
            "timbro_received_sync_environment",
            "timbro_received_sync_cursor",
        ])
        if company.timbro_connection_state != "connected" or not company.timbro_source_connection_id:
            raise TimbroHttpError(
                "received_document_connection_unavailable",
                "Connect this Odoo company to Timbro before synchronizing received documents",
                retryable=False,
                action="Complete or recover the Timbro connection",
            )
        client = client or self._client_for_company(company)
        binding_matches = (
            company.timbro_received_sync_source_connection_id == company.timbro_source_connection_id
            and company.timbro_received_sync_environment == company.timbro_environment
        )
        cursor = company.timbro_received_sync_cursor if binding_matches else None
        page = client.list_received_documents(cursor=cursor or None, limit=50)
        data = page.get("data")
        if page.get("object") != "list" or not isinstance(data, list) or not isinstance(page.get("has_more"), bool):
            raise TimbroHttpError(
                "received_document_page_invalid",
                "Timbro returned an invalid received-document page",
                retryable=True,
                action="Retry received-document synchronization",
            )
        for summary in data:
            if not isinstance(summary, dict):
                raise TimbroHttpError(
                    "received_document_page_invalid",
                    "Timbro returned an invalid received-document summary",
                    retryable=True,
                    action="Retry received-document synchronization",
                )
            self._upsert_summary(company, summary)
        next_cursor = page.get("next_cursor") if page["has_more"] else False
        if page["has_more"] and not next_cursor:
            raise TimbroHttpError(
                "received_document_cursor_missing",
                "Timbro omitted the cursor for a continued received-document page",
                retryable=True,
                action="Retry received-document synchronization",
            )
        company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "timbro_received_sync_cursor": next_cursor,
            "timbro_received_sync_source_connection_id": company.timbro_source_connection_id or False,
            "timbro_received_sync_environment": company.timbro_environment,
            "timbro_received_sync_state": "ready",
            "timbro_received_last_sync_at": fields.Datetime.now(),
            "timbro_received_sync_error": False,
        })
        return len(data)

    def _match_partner(self):
        for record in self.filtered(lambda candidate: not candidate.partner_id):
            self.env.cr.execute(
                """SELECT id FROM res_partner
                     WHERE regexp_replace(coalesce(vat, ''), '[^0-9]', '', 'g') = %s
                       AND (company_id IS NULL OR company_id = %s)
                     ORDER BY company_id NULLS LAST, id
                     LIMIT 2""",
                (record.issuer_tax_id, record.company_id.id),
            )
            partner_ids = [row[0] for row in self.env.cr.fetchall()]
            if len(partner_ids) == 1:
                record.sudo().with_context(**{_INTERNAL: True}).write({"partner_id": partner_ids[0]})

    @api.model
    def _claim_hydration(self):
        now = fields.Datetime.now()
        token = str(uuid.uuid4())
        self.env.cr.execute(
            f"""UPDATE {self._table}
                   SET hydration_resume_state = CASE
                           WHEN hydration_state IN ('retry', 'processing') THEN hydration_resume_state
                           ELSE hydration_state
                       END,
                       hydration_state = 'processing',
                       attempt_count = attempt_count + 1,
                       lease_token = %s,
                       lease_until = %s
                 WHERE id = (
                   SELECT received.id FROM {self._table} received
                     JOIN res_company company ON company.id = received.company_id
                    WHERE company.timbro_connection_state = 'connected'
                      AND received.environment = company.timbro_environment
                      AND received.source_connection_id = company.timbro_source_connection_id
                      AND ((received.hydration_state IN ('metadata_pending', 'artifact_pending', 'retry')
                            AND received.next_attempt_at <= %s)
                        OR (received.hydration_state = 'processing'
                            AND received.lease_until IS NOT NULL AND received.lease_until <= %s))
                    ORDER BY received.next_attempt_at, received.id
                    FOR UPDATE OF received SKIP LOCKED LIMIT 1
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

    def _assert_lease(self, token):
        self.env.cr.execute(
            f"""SELECT id FROM {self._table}
                 WHERE id = %s AND hydration_state = 'processing' AND lease_token = %s
                   AND lease_until > %s
                 FOR UPDATE""",
            (self.id, token, fields.Datetime.now()),
        )
        if not self.env.cr.fetchone():
            raise LeaseLost("The received-document hydration lease was lost")

    def _finish_hydration(self, token, state, **values):
        values.update({
            "hydration_state": state,
            "hydration_resume_state": False if state == "ready" else values.get("hydration_resume_state"),
            "lease_token": False,
            "lease_until": False,
            "last_error_code": False,
            "last_error_message": False,
            "next_attempt_at": False if state == "ready" else values.get("next_attempt_at"),
        })
        self._fenced_write(token, values)

    def _fenced_write(self, token, values):
        values = {key: (None if value is False else value) for key, value in values.items()}
        self.env.cr.execute(
            f"UPDATE {self._table} SET {', '.join(f'{key} = %s' for key in values)} "
            "WHERE id = %s AND hydration_state = 'processing' AND lease_token = %s AND lease_until > %s",
            (*values.values(), self.id, token, fields.Datetime.now()),
        )
        if self.env.cr.rowcount != 1:
            raise LeaseLost("The received-document hydration lease was lost")
        self.invalidate_recordset(list(values))

    def _hydrate_claimed(self, client=None):
        self.ensure_one()
        token = self.lease_token
        stage = self.hydration_resume_state
        try:
            with self.env.cr.savepoint():
                self._lock_current_source_connection()
                client = client or self._client_for_company(self.company_id)
                if stage == "metadata_pending":
                    resource = client.get_received_document(self.fiscal_reception_id)
                    values = self._summary_values(self.company_id, resource.get("summary") or {})
                    expected_digest = str(resource.get("received_xml_sha256") or "")
                    if not re.fullmatch(r"[0-9a-f]{64}", expected_digest):
                        raise TimbroHttpError(
                            "received_document_digest_invalid",
                            "Timbro returned an invalid received-document digest",
                            retryable=True,
                            action="Retry received-document synchronization",
                        )
                    self._assert_lease(token)
                    self._finish_hydration(
                        token,
                        "artifact_pending",
                        expected_xml_sha256=expected_digest,
                        not_received_reason=resource.get("not_received_reason") or False,
                        next_attempt_at=fields.Datetime.now(),
                        **{
                            key: value for key, value in values.items()
                            if key not in {"company_id", "fiscal_reception_id"}
                        },
                    )
                    return
                if stage != "artifact_pending":
                    raise TimbroHttpError(
                        "received_document_state_invalid",
                        "The received-document hydration stage is invalid",
                        retryable=False,
                        action="Inspect the received document",
                    )
                if self.reception_state != "received":
                    self._assert_lease(token)
                    self._finish_hydration(token, "ready")
                    return
                artifact = client.received_document_artifact(self.fiscal_reception_id)
                if artifact.sha256 != self.expected_xml_sha256:
                    raise TimbroHttpError(
                        "received_document_projection_mismatch",
                        "The received XML differs from the retained Timbro digest",
                        retryable=True,
                        action="Retry the received document download",
                    )
                snapshot = parse_received_ecf(artifact.content)
                self._validate_xml_identity(snapshot)
                self._assert_lease(token)
                attachment = self._archive_xml(artifact)
                currency = self.env["res.currency"].search([("name", "=", snapshot["currency"])], limit=1)
                if not currency:
                    raise ReceivedXmlError(
                        "currency_missing",
                        f"Configure currency {snapshot['currency']} in Odoo before importing this e-CF",
                    )
                line_commands = [Command.clear()]
                line_commands.extend(Command.create(self._line_values(item, currency)) for item in snapshot["lines"])
                ready_values = {
                    "hydration_state": "ready",
                    "hydration_resume_state": False,
                    "lease_token": False,
                    "lease_until": False,
                    "last_error_code": False,
                    "last_error_message": False,
                    "next_attempt_at": False,
                    "issuer_name": snapshot["issuer_name"] or False,
                    "buyer_name": snapshot["buyer_name"] or False,
                    "xml_sha256": artifact.sha256,
                    "xml_attachment_id": attachment.id,
                    "parsed_snapshot_json": json.dumps(
                        snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                    ),
                    "issued_on": snapshot["issued_on"],
                    "signed_at": snapshot["signed_at"] or False,
                    "currency_id": currency.id,
                    "exchange_rate_text": snapshot["exchange_rate"],
                    "tax_included": snapshot["tax_included"],
                    "purchase_order_number": snapshot["purchase_order_number"] or False,
                    "modified_fiscal_number": snapshot["modified_fiscal_number"] or False,
                    "modification_code": snapshot["modification_code"] or False,
                    "total_amount_text": snapshot["total_amount"],
                    "taxable_amount_text": snapshot["taxable_amount"],
                    "exempt_amount_text": snapshot["exempt_amount"],
                    "itbis_amount_text": snapshot["itbis_amount"],
                    "additional_tax_amount_text": snapshot["additional_tax_amount"],
                    "generic_additional_tax_amount_text": snapshot["generic_additional_tax_amount"],
                    "legal_tip_amount_text": snapshot["legal_tip_amount"],
                    "itbis_withheld_text": snapshot["itbis_withheld"],
                    "isr_withheld_text": snapshot["isr_withheld"],
                    "amount_total": float(Decimal(snapshot["total_amount"])),
                    "dop_total_amount_text": snapshot["dop_totals"]["total_amount"],
                    "dop_taxable_amount_text": snapshot["dop_totals"]["taxable_amount"],
                    "dop_exempt_amount_text": snapshot["dop_totals"]["exempt_amount"],
                    "dop_itbis_amount_text": snapshot["dop_totals"]["itbis_amount"],
                    "dop_additional_tax_amount_text": snapshot["dop_totals"]["additional_tax_amount"],
                    "dop_generic_additional_tax_amount_text": snapshot["dop_totals"]["generic_additional_tax_amount"],
                    "dop_legal_tip_amount_text": snapshot["dop_totals"]["legal_tip_amount"],
                    "line_ids": line_commands,
                }
                self.sudo().with_context(**{_INTERNAL: True}).write(ready_values)
                self.invalidate_recordset()
                self.line_ids._auto_match()
                self._match_partner()
        except (TimbroHttpError, ReceivedXmlError) as error:
            retryable = isinstance(error, TimbroHttpError) and error.retryable
            try:
                self._fenced_write(token, {
                    "hydration_state": "retry" if retryable else "action_required",
                    "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count) if retryable else False,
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
            _logger.exception("Unexpected received-document hydration failure for %s", self.id)
            try:
                self._fenced_write(token, {
                    "hydration_state": "retry",
                    "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count),
                    "lease_token": False,
                    "lease_until": False,
                    "last_error_code": "received_document_worker_failure",
                    "last_error_message": _("Review the Odoo server log; synchronization will retry"),
                })
            except LeaseLost:
                return

    def _validate_xml_identity(self, snapshot):
        self.ensure_one()
        if (
            snapshot["fiscal_number"] != self.fiscal_number
            or snapshot["document_type"] != self.document_type
            or _digits(snapshot["issuer_tax_id"]) != self.issuer_tax_id
            or _digits(snapshot["buyer_tax_id"]) != self.buyer_tax_id
        ):
            raise ReceivedXmlError(
                "received_document_identity_conflict",
                "The signed XML identity differs from the Timbro reception record",
            )

    def _archive_xml(self, artifact):
        self.ensure_one()
        artifact_id = f"received-document:{self.environment}:{self.fiscal_reception_id}"
        existing = self.env["ir.attachment"].sudo().search([
            ("company_id", "=", self.company_id.id),
            ("timbro_artifact_id", "=", artifact_id),
        ], limit=1)
        if existing:
            if (
                existing.res_model != self._name
                or existing.res_id != self.id
                or existing.timbro_artifact_kind != "received_signed_document"
                or existing.timbro_artifact_sha256 != artifact.sha256
            ):
                raise TimbroHttpError(
                    "received_document_artifact_identity_conflict",
                    "The retained received-document artifact has different identity or content",
                    retryable=False,
                    action="Inspect the retained XML and reconcile the received document",
                )
            return existing
        values = {
            "name": self.env["ir.attachment"]._timbro_safe_artifact_name(
                self.fiscal_reception_id, "received signed document", artifact.media_type
            ),
            "type": "binary",
            "datas": base64.b64encode(artifact.content),
            "mimetype": artifact.media_type,
            "res_model": self._name,
            "res_id": self.id,
            "company_id": self.company_id.id,
            "timbro_artifact_id": artifact_id,
            "timbro_artifact_kind": "received_signed_document",
            "timbro_artifact_sha256": artifact.sha256,
        }
        try:
            with self.env.cr.savepoint():
                return self.env["ir.attachment"].sudo().with_context(
                    l10n_do_timbro_internal_artifact=True
                ).create(values)
        except IntegrityError:
            existing = self.env["ir.attachment"].sudo().search([
                ("company_id", "=", self.company_id.id),
                ("timbro_artifact_id", "=", artifact_id),
            ], limit=1)
            if existing:
                if (
                    existing.res_model == self._name
                    and existing.res_id == self.id
                    and existing.timbro_artifact_kind == "received_signed_document"
                    and existing.timbro_artifact_sha256 == artifact.sha256
                ):
                    return existing
                raise TimbroHttpError(
                    "received_document_artifact_identity_conflict",
                    "The retained received-document artifact has different identity or content",
                    retryable=False,
                    action="Inspect the retained XML and reconcile the received document",
                )
            raise

    def _line_values(self, item, currency):
        return {
            "line_number": item["line_number"],
            "item_code": item["item_code"] or False,
            "item_name": item["item_name"],
            "description": item["description"] or False,
            "quantity_text": item["quantity"],
            "quantity": float(Decimal(item["quantity"])),
            "measurement_unit_code": item["measurement_unit"] or False,
            "unit_price_text": item["unit_price"],
            "unit_price": float(Decimal(item["unit_price"])),
            "discount_text": item["discount"],
            "surcharge_text": item["surcharge"],
            "billing_indicator": item["billing_indicator"],
            "good_or_service": item["good_or_service"] or False,
            "amount_text": item["amount"],
            "amount": float(Decimal(item["amount"])),
            "unit_price_dop_text": item["unit_price_dop"],
            "discount_dop_text": item["discount_dop"],
            "surcharge_dop_text": item["surcharge_dop"],
            "amount_dop_text": item["amount_dop"],
            "additional_tax_codes": ",".join(item["additional_tax_codes"]) or False,
            "itbis_withheld_text": item["itbis_withheld"],
            "isr_withheld_text": item["isr_withheld"],
            "currency_id": currency.id,
            "include_in_bill": item["billing_indicator"] != "5",
        }

    @api.model
    def _cron_sync(self, hydration_limit=20):
        companies = self.env["res.company"].sudo().search([
            ("timbro_connection_state", "=", "connected"),
            ("timbro_origin", "!=", False),
        ])
        for company in companies:
            try:
                with self.env.cr.savepoint():
                    self._sync_company_page(company)
            except TimbroHttpError as error:
                company.with_context(l10n_do_timbro_connection_internal=True).write({
                    "timbro_received_sync_state": "action_required" if not error.retryable else "retry",
                    "timbro_received_sync_error": str(error),
                })
            except Exception:
                _logger.exception("Unexpected received-document page failure for company %s", company.id)
                company.with_context(l10n_do_timbro_connection_internal=True).write({
                    "timbro_received_sync_state": "retry",
                    "timbro_received_sync_error": _(
                        "Odoo could not synchronize received documents; review the server log and retry"
                    ),
                })
            self.env.cr.commit()
        for _index in range(hydration_limit):
            record = self._claim_hydration()
            if not record:
                break
            record._hydrate_claimed()
            self.env.cr.commit()
        self.env["l10n_do_timbro.received_response_outbox"]._cron_drain()
        return True

    def action_sync_now(self):
        if not self.env.user.has_group("l10n_do_timbro.group_timbro_manager"):
            raise AccessError(_("Only a Timbro manager can synchronize received documents"))
        self._sync_company_page(self.env.company)
        return {"type": "ir.actions.client", "tag": "reload"}

    def action_retry_hydration(self):
        for record in self:
            if record.hydration_state != "action_required" or not record.hydration_resume_state:
                raise UserError(_("This received document has no retryable hydration step"))
            if (
                record.company_id.timbro_connection_state != "connected"
                or record.environment != record.company_id.timbro_environment
                or record.source_connection_id != record.company_id.timbro_source_connection_id
            ):
                raise UserError(_("Reconnect this company to the same Timbro environment before retrying"))
            record.sudo().with_context(**{_INTERNAL: True}).write({
                "hydration_state": record.hydration_resume_state,
                "next_attempt_at": fields.Datetime.now(),
                "last_error_code": False,
                "last_error_message": False,
            })
        return True

    def action_open_xml(self):
        self.ensure_one()
        if not self.xml_attachment_id:
            raise UserError(_("The signed XML is not available yet"))
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{self.xml_attachment_id.id}?download=true",
            "target": "self",
        }

    def _queue_response(self, decision):
        self.ensure_one()
        try:
            self._lock_current_source_connection()
        except TimbroHttpError as error:
            raise UserError(_("%(message)s. %(action)s", message=str(error), action=error.action)) from error
        self.env.cr.execute(f"SELECT id FROM {self._table} WHERE id = %s FOR UPDATE", (self.id,))
        self.invalidate_recordset(["response_status", "response_outbox_id"])
        if self.reception_state != "received" or self.hydration_state != "ready":
            raise UserError(_("Wait until the received document is ready for review"))
        if self.response_status != "pending":
            raise UserError(_("This received document already has a commercial decision"))
        motive = (self.response_motive_draft or "").strip() if decision == "rejected" else False
        if decision == "rejected" and not motive:
            raise ValidationError(_("Enter the commercial rejection motive"))
        if motive and (len(motive) > 250 or _XML_10_FORBIDDEN.search(motive)):
            raise ValidationError(_(
                "The commercial rejection motive must be at most 250 XML-safe characters"
            ))
        outbox = self.env["l10n_do_timbro.received_response_outbox"]._create_for_document(
            self, decision, motive
        )
        self.sudo().with_context(**{_INTERNAL: True}).write({"response_outbox_id": outbox.id})
        return True

    def action_accept(self):
        return self._queue_response("accepted")

    def action_reject(self):
        return self._queue_response("rejected")

    def action_retry_response(self):
        self.ensure_one()
        if not self.response_outbox_id:
            raise UserError(_("This received document has no commercial response to retry"))
        self.response_outbox_id._retry_blocked()
        return True

    def _validate_vendor_bill_creation(self, included):
        self.ensure_one()
        self._vendor_bill_move_type()
        if self.hydration_state != "ready" or self.reception_state != "received":
            raise UserError(_("Wait until the received document is ready"))
        if not self.partner_id:
            raise ValidationError(_("Select the supplier before creating the vendor bill"))
        included = self.line_ids.filtered("include_in_bill")
        if not included:
            raise ValidationError(_("The received document has no billable lines"))
        blockers = included.filtered(lambda line: not line.account_id or line.mapping_state != "ready")
        if blockers:
            raise ValidationError(_("Map every billable line to an expense account and compatible taxes"))
        if self.company_id.currency_id != self.env.ref("base.DOP"):
            raise ValidationError(_("The Dominican company currency must be DOP to apply the signed exchange rate"))
        if any(Decimal(value or "0") for value in (
            self.itbis_withheld_text,
            self.isr_withheld_text,
        )) or any(
            Decimal(line.itbis_withheld_text or "0") or Decimal(line.isr_withheld_text or "0")
            for line in included
        ):
            raise ValidationError(_(
                "Configure the withholding accounting before creating a bill from this received e-CF"
            ))
        if Decimal(self.additional_tax_amount_text or "0") or any(
            line.additional_tax_codes for line in included
        ):
            raise ValidationError(_(
                "Configure the additional-tax mapping before creating a bill from this received e-CF"
            ))

    def _prepare_vendor_bill_line_values(self, source_line):
        self.ensure_one()
        return source_line._bill_line_values()

    def _vendor_bill_move_type(self):
        self.ensure_one()
        move_type = _VENDOR_BILL_MOVE_TYPES.get(self.document_type)
        if not move_type:
            raise ValidationError(_(
                "E%(document_type)s is not a received supplier document that can become an ordinary vendor bill",
                document_type=self.document_type,
            ))
        return move_type

    def _prepare_vendor_bill_values(self, included):
        self.ensure_one()
        move_type = self._vendor_bill_move_type()
        document_type = self.env["l10n_latam.document.type"].search([
            ("country_id", "=", self.env.ref("base.do").id),
            ("code", "=", self.document_type),
        ], limit=1)
        return {
            "move_type": move_type,
            "company_id": self.company_id.id,
            "partner_id": self.partner_id.id,
            "currency_id": self.currency_id.id,
            "invoice_currency_rate": (
                float(Decimal("1") / Decimal(self.exchange_rate_text))
                if self.currency_id != self.company_id.currency_id
                else 1.0
            ),
            "invoice_date": self.issued_on,
            "ref": self.fiscal_number,
            "l10n_latam_document_type_id": document_type.id or False,
            "l10n_latam_document_number": self.fiscal_number[3:],
            "invoice_line_ids": [
                Command.create(self._prepare_vendor_bill_line_values(line)) for line in included
            ],
        }

    def _validate_and_link_vendor_bill(self, move, included):
        self.ensure_one()
        move_lines = move.invoice_line_ids.filtered(lambda line: line.display_type == "product")
        if len(move_lines) != len(included):
            raise ValidationError(_("The draft bill did not preserve every received e-CF line"))
        move_lines_by_sequence = {line.sequence: line for line in move_lines}
        if len(move_lines_by_sequence) != len(move_lines):
            raise ValidationError(_("The draft bill line ordering is ambiguous"))
        for source_line in included:
            move_line = move_lines_by_sequence.get(source_line.line_number)
            if not move_line:
                raise ValidationError(_("The draft bill did not retain a received e-CF line identity"))
            projected = move_line.price_total if self.tax_included else move_line.price_subtotal
            if not self.currency_id.is_zero(float(Decimal(str(projected)) - Decimal(source_line.amount_text))):
                raise ValidationError(_(
                    "A draft bill line does not match the signed e-CF amount; review its taxes and discount"
                ))
            move_line.sudo().with_context(l10n_do_timbro_internal_projection=True).write({
                "timbro_received_document_line_id": source_line.id,
            })
        difference = Decimal(str(move.amount_total)) - Decimal(self.total_amount_text)
        if not self.currency_id.is_zero(float(difference)):
            raise ValidationError(_(
                "The draft bill total does not match the signed e-CF; review taxes, discounts, "
                "surcharges, and withholding"
            ))
        move.sudo().with_context(l10n_do_timbro_internal_projection=True).write({
            "timbro_received_document_id": self.id,
        })

    def action_create_vendor_bill(self):
        self.ensure_one()
        self.env.cr.execute(f"SELECT id FROM {self._table} WHERE id = %s FOR UPDATE", (self.id,))
        self.invalidate_recordset(["vendor_bill_ids"])
        if self.vendor_bill_id:
            return self._open_vendor_bill()
        included = self.line_ids.filtered("include_in_bill")
        self._validate_vendor_bill_creation(included)
        move = self.env["account.move"].with_company(self.company_id).create(
            self._prepare_vendor_bill_values(included)
        )
        try:
            self._validate_and_link_vendor_bill(move, included)
        except Exception:
            move.unlink()
            raise
        self.invalidate_recordset(["vendor_bill_ids", "vendor_bill_id"])
        return self._open_vendor_bill()

    def _open_vendor_bill(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Factura de proveedor"),
            "res_model": "account.move",
            "res_id": self.vendor_bill_id.id,
            "view_mode": "form",
            "target": "current",
        }

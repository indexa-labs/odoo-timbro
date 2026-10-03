# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from psycopg2 import IntegrityError

from .client import TimbroHttpError
from .l10n_latam_document_type import DOCUMENT_TYPE_NAMES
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
            "Timbro envió la fecha de un comprobante recibido sin zona horaria",
            retryable=True,
            action="Lo intentaremos otra vez automáticamente.",
        )
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise TimbroHttpError(
            "received_document_response_invalid",
            "Timbro envió una fecha de comprobante recibido que Odoo no reconoce",
            retryable=True,
            action="Lo intentaremos otra vez automáticamente.",
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).replace(tzinfo=None)


class TimbroReceivedDocument(models.Model):
    _name = "l10n_do_timbro.received_document"
    _description = "Comprobante recibido"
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
    fiscal_reception_id = fields.Char(
        string="Recepción en Timbro",
        required=True,
        readonly=True,
        copy=False,
        index=True,
    )
    environment = fields.Selection(
        [("sandbox", "Pruebas"), ("certification", "Certificación"), ("production", "En vivo")],
        string="Ambiente",
        required=True,
        readonly=True,
        copy=False,
    )
    fiscal_number = fields.Char(string="e-NCF", required=True, readonly=True, copy=False, index=True)
    document_type = fields.Selection(
        [(code, f"{DOCUMENT_TYPE_NAMES[code]} (E{code})") for code in _DOCUMENT_TYPES],
        string="Tipo de e-CF",
        readonly=True,
        copy=False,
    )
    reception_state = fields.Selection(
        [("received", "Recibido"), ("not_received", "No recibido")],
        string="Estado de la recepción",
        required=True,
        readonly=True,
        copy=False,
    )
    not_received_reason = fields.Char(string="Motivo de no recepción", readonly=True, copy=False)
    received_at = fields.Datetime(string="Recibido", required=True, readonly=True, copy=False, index=True)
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
            ("pending", "Por decidir"),
            ("accepted", "Aceptado"),
            ("rejected", "Rechazado"),
        ],
        string="Decisión comercial",
        required=True,
        readonly=True,
        copy=False,
    )
    response_submission_state = fields.Selection(
        [
            ("pending", "Pendiente"),
            ("in_flight", "Enviando"),
            ("submitted", "Enviado"),
            ("dgii_rejected", "Rechazado por la DGII"),
            ("submission_refused", "Envío rechazado"),
            ("signing_refused", "Firma rechazada"),
            ("construction_refused", "No se pudo preparar"),
            ("authentication_failed", "Autenticación fallida"),
            ("unavailable", "Servicio no disponible"),
            ("outcome_unknown", "Sin confirmar"),
        ],
        string="Envío de la decisión a la DGII",
        readonly=True,
        copy=False,
    )
    response_recorded_at = fields.Datetime(string="Decisión registrada", readonly=True, copy=False)
    response_motive = fields.Char(string="Motivo del rechazo", readonly=True, copy=False)
    response_motive_draft = fields.Char(
        string="Motivo de rechazo",
        size=250,
        copy=False,
        help="Obligatorio para rechazar. Se envía una sola vez con tu decisión.",
    )

    hydration_state = fields.Selection(
        [
            ("metadata_pending", "Descargando datos"),
            ("artifact_pending", "Descargando XML"),
            ("processing", "Procesando"),
            ("retry", "Esperando otro intento"),
            ("ready", "Listo para revisar"),
            ("action_required", "Requiere atención"),
        ],
        string="Estado",
        required=True,
        default="metadata_pending",
        readonly=True,
        copy=False,
        index=True,
    )
    hydration_resume_state = fields.Selection(
        [("metadata_pending", "Metadatos"), ("artifact_pending", "XML")],
        string="Paso pendiente",
        readonly=True,
        copy=False,
    )
    attempt_count = fields.Integer(string="Intentos", default=0, readonly=True, copy=False)
    next_attempt_at = fields.Datetime(
        string="Próximo intento",
        default=fields.Datetime.now,
        readonly=True,
        copy=False,
        index=True,
    )
    lease_token = fields.Char(readonly=True, copy=False)
    lease_until = fields.Datetime(readonly=True, copy=False)
    last_error_code = fields.Char(string="Código del último problema", readonly=True, copy=False)
    last_error_message = fields.Text(string="Último problema", readonly=True, copy=False)

    expected_xml_sha256 = fields.Char(string="Huella SHA-256 esperada", readonly=True, copy=False)
    xml_sha256 = fields.Char(string="Huella SHA-256 del XML", readonly=True, copy=False)
    xml_attachment_id = fields.Many2one(
        "ir.attachment",
        string="XML firmado",
        readonly=True,
        copy=False,
        ondelete="restrict",
    )
    parsed_snapshot_json = fields.Text(string="Datos leídos del XML", readonly=True, copy=False)
    issued_on = fields.Date(string="Fecha de emisión", readonly=True, copy=False)
    signed_at = fields.Datetime(string="Fecha de firma", readonly=True, copy=False)
    currency_id = fields.Many2one("res.currency", string="Moneda", readonly=True, copy=False)
    is_foreign_currency = fields.Boolean(string="En otra moneda", compute="_compute_is_foreign_currency")
    exchange_rate_text = fields.Char(string="Tasa de cambio", readonly=True, copy=False)
    tax_included = fields.Boolean(string="Precios con impuestos incluidos", readonly=True, copy=False)
    purchase_order_number = fields.Char(string="Número de orden de compra", readonly=True, copy=False)
    modified_fiscal_number = fields.Char(string="e-NCF modificado", readonly=True, copy=False)
    modification_code = fields.Char(string="Código de modificación", readonly=True, copy=False)
    total_amount_text = fields.Char(string="Total firmado", readonly=True, copy=False)
    taxable_amount_text = fields.Char(string="Monto gravado", readonly=True, copy=False)
    exempt_amount_text = fields.Char(string="Monto exento", readonly=True, copy=False)
    itbis_amount_text = fields.Char(string="ITBIS", readonly=True, copy=False)
    additional_tax_amount_text = fields.Char(string="Impuestos adicionales", readonly=True, copy=False)
    generic_additional_tax_amount_text = fields.Char(string="Otros impuestos adicionales", readonly=True, copy=False)
    legal_tip_amount_text = fields.Char(string="Propina legal", readonly=True, copy=False)
    itbis_withheld_text = fields.Char(string="ITBIS retenido", readonly=True, copy=False)
    isr_withheld_text = fields.Char(string="ISR retenido", readonly=True, copy=False)
    amount_total = fields.Monetary(string="Total", currency_field="currency_id", readonly=True, copy=False)
    dop_total_amount_text = fields.Char(string="Total fiscal en DOP", readonly=True, copy=False)
    dop_taxable_amount_text = fields.Char(string="Gravado fiscal en DOP", readonly=True, copy=False)
    dop_exempt_amount_text = fields.Char(string="Exento fiscal en DOP", readonly=True, copy=False)
    dop_itbis_amount_text = fields.Char(string="ITBIS fiscal en DOP", readonly=True, copy=False)
    dop_additional_tax_amount_text = fields.Char(string="Impuestos adicionales en DOP", readonly=True, copy=False)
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
        string="Respuesta por enviar",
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
        "Este comprobante recibido ya está guardado en este negocio.",
    )
    _fiscal_number_company_unique = models.Constraint(
        "unique(company_id, environment, fiscal_number)",
        "Este e-NCF recibido ya está guardado en este negocio.",
    )

    _projected_fields = {
        "company_id",
        "source_connection_id",
        "fiscal_reception_id",
        "environment",
        "fiscal_number",
        "document_type",
        "reception_state",
        "not_received_reason",
        "received_at",
        "issuer_tax_id",
        "issuer_name",
        "buyer_tax_id",
        "buyer_name",
        "response_status",
        "response_submission_state",
        "response_recorded_at",
        "response_motive",
        "hydration_state",
        "hydration_resume_state",
        "attempt_count",
        "next_attempt_at",
        "lease_token",
        "lease_until",
        "last_error_code",
        "last_error_message",
        "expected_xml_sha256",
        "xml_sha256",
        "xml_attachment_id",
        "parsed_snapshot_json",
        "issued_on",
        "signed_at",
        "currency_id",
        "exchange_rate_text",
        "tax_included",
        "purchase_order_number",
        "modified_fiscal_number",
        "modification_code",
        "total_amount_text",
        "taxable_amount_text",
        "exempt_amount_text",
        "itbis_amount_text",
        "additional_tax_amount_text",
        "itbis_withheld_text",
        "isr_withheld_text",
        "amount_total",
        "dop_total_amount_text",
        "dop_taxable_amount_text",
        "dop_exempt_amount_text",
        "dop_itbis_amount_text",
        "dop_additional_tax_amount_text",
        "line_ids",
        "response_outbox_id",
    }
    _user_line_mapping_fields = frozenset({"product_id", "product_uom_id", "account_id", "tax_ids", "include_in_bill"})

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get(_INTERNAL):
            raise AccessError(self.env._("Los comprobantes recibidos llegan solo desde Timbro."))
        self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro")
        return super().create(vals_list)

    def _is_user_line_mapping_update(self, commands):
        if len(self) != 1 or not isinstance(commands, list) or not commands:
            return False

        own_line_ids = set(self.line_ids.ids)
        updated_line_ids = set()
        for command in commands:
            if (
                not isinstance(command, (tuple, list))
                or len(command) != 3
                or not isinstance(command[0], int)
                or isinstance(command[0], bool)
                or command[0] != Command.UPDATE
                or type(command[1]) is not int
                or command[1] not in own_line_ids
                or command[1] in updated_line_ids
                or not isinstance(command[2], dict)
                or not command[2]
                or not set(command[2]).issubset(self._user_line_mapping_fields)
            ):
                return False
            updated_line_ids.add(command[1])
        return True

    def write(self, values):
        projected_fields = self._projected_fields.intersection(values)
        if projected_fields and (not self.env.su or not self.env.context.get(_INTERNAL)):
            # Odoo applies One2many UPDATE by child ID; validate that it belongs to
            # this document before allowing the existing line-level mapping guards.
            allowed_mapping_update = projected_fields == {"line_ids"} and self._is_user_line_mapping_update(
                values["line_ids"]
            )
            if not allowed_mapping_update:
                raise AccessError(
                    self.env._("Los datos del comprobante recibido los actualiza solo la conexión con Timbro.")
                )
        if "partner_id" in values:
            locked = self.filtered("vendor_bill_id")
            if locked:
                raise UserError(
                    self.env._("No puedes cambiar el comprobante después de crear su factura de proveedor.")
                )
        return super().write(values)

    @api.depends("vendor_bill_ids")
    def _compute_vendor_bill_id(self):
        for record in self:
            record.vendor_bill_id = record.vendor_bill_ids[:1]

    @api.depends("currency_id")
    def _compute_is_foreign_currency(self):
        for record in self:
            record.is_foreign_currency = bool(record.currency_id and record.currency_id.name != "DOP")

    @api.ondelete(at_uninstall=False)
    def _unlink_except_retained_receipt(self):
        if self:
            raise AccessError(
                self.env._("Los comprobantes recibidos se conservan para auditoría y no se pueden borrar.")
            )

    @api.model
    def _client_for_company(self, company):
        return company._timbro_client()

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
                "Este comprobante pertenece a una conexión con Timbro que ya no está activa",
                retryable=False,
                action="Revisa el comprobante guardado; los nuevos llegan por la conexión actual.",
            )

    @api.model
    def _summary_values(self, company, summary: dict) -> dict:
        try:
            source_connection_id = str(uuid.UUID(str(company.timbro_source_connection_id)))
            reception_id = str(uuid.UUID(str(summary["id"])))
            environment = str(summary["environment"])
            fiscal_number = str(summary["eNcf"])
            state = {"received": "received", "notReceived": "not_received"}[str(summary["state"])]
            issuer_tax_id = _digits(summary["issuerTaxId"])
            buyer_tax_id = _digits(summary["buyerTaxId"])
            received_at = _utc_naive(summary["receivedAt"])
            response = summary["commercialResponse"]
            response_status = {
                "notReviewable": "not_reviewable",
                "pending": "pending",
                "accepted": "accepted",
                "rejected": "rejected",
            }[str(response["status"])]
        except (KeyError, TypeError, ValueError) as exc:
            raise TimbroHttpError(
                "received_document_response_invalid",
                "Timbro envió incompleto un comprobante recibido",
                retryable=True,
                action="Lo intentaremos otra vez automáticamente.",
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
                "Timbro envió un comprobante que no es para tu negocio",
                retryable=False,
                action="Revisa el RNC de tu negocio y tu conexión con Timbro.",
            )
        submission_state_value = response.get("submissionState")
        submission_states = {
            "pending": "pending",
            "inFlight": "in_flight",
            "submitted": "submitted",
            "dgiiRejected": "dgii_rejected",
            "submissionRefused": "submission_refused",
            "signingRefused": "signing_refused",
            "constructionRefused": "construction_refused",
            "authenticationFailed": "authentication_failed",
            "unavailable": "unavailable",
            "outcomeUnknown": "outcome_unknown",
        }
        submission_state = (
            submission_states.get(submission_state_value) if isinstance(submission_state_value, str) else None
        )
        submission_state_valid = submission_state_value is None or submission_state is not None
        recorded_at = response.get("recordedAt")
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
            not submission_state_valid
            or not response_shape_valid
            or (state == "received" and response_status == "not_reviewable")
            or (state == "not_received" and response_status != "not_reviewable")
        ):
            raise TimbroHttpError(
                "received_document_response_invalid",
                "Timbro envió una respuesta comercial que Odoo no reconoce",
                retryable=True,
                action="Lo intentaremos otra vez automáticamente.",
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
        record = self.sudo().search(
            [
                ("company_id", "=", company.id),
                ("environment", "=", values["environment"]),
                ("fiscal_reception_id", "=", values["fiscal_reception_id"]),
            ],
            limit=1,
        )
        if record:
            record._assert_summary_identity(values)
            record.with_context(**{_INTERNAL: True}).write(
                {key: value for key, value in values.items() if key not in {"company_id", "fiscal_reception_id"}}
            )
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
            (self[field_name].id if field_name == "company_id" else self[field_name]) != values[field_name]
            for field_name in immutable_fields
        ):
            raise TimbroHttpError(
                "received_document_identity_conflict",
                "Timbro cambió datos que no pueden cambiar en un comprobante recibido",
                retryable=False,
                action="Revisa el comprobante en Timbro antes de continuar.",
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
        company.invalidate_recordset(
            [
                "timbro_source_connection_id",
                "timbro_environment",
                "timbro_received_sync_source_connection_id",
                "timbro_received_sync_environment",
                "timbro_received_sync_cursor",
            ]
        )
        if company.timbro_connection_state != "connected" or not company.timbro_source_connection_id:
            raise TimbroHttpError(
                "received_document_connection_unavailable",
                "Conecta Odoo con Timbro para recibir comprobantes",
                retryable=False,
                action="Hazlo en Facturación › Configuración › Ajustes.",
            )
        client = client or self._client_for_company(company)
        binding_matches = (
            company.timbro_received_sync_source_connection_id == company.timbro_source_connection_id
            and company.timbro_received_sync_environment == company.timbro_environment
        )
        cursor = company.timbro_received_sync_cursor if binding_matches else None
        page = client.list_received_documents(cursor=cursor or None, limit=50)
        data = page.get("data")
        if page.get("object") != "list" or not isinstance(data, list) or not isinstance(page.get("hasMore"), bool):
            raise TimbroHttpError(
                "received_document_page_invalid",
                "Timbro envió una lista de comprobantes que Odoo no reconoce",
                retryable=True,
                action="Lo intentaremos otra vez automáticamente.",
            )
        for summary in data:
            if not isinstance(summary, dict):
                raise TimbroHttpError(
                    "received_document_page_invalid",
                    "Timbro envió un comprobante recibido que Odoo no reconoce",
                    retryable=True,
                    action="Lo intentaremos otra vez automáticamente.",
                )
            self._upsert_summary(company, summary)
        next_cursor = page.get("nextCursor") if page["hasMore"] else False
        if page["hasMore"] and not next_cursor:
            raise TimbroHttpError(
                "received_document_cursor_missing",
                "Timbro no indicó cómo seguir con la lista de comprobantes",
                retryable=True,
                action="Lo intentaremos otra vez automáticamente.",
            )
        company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_received_sync_cursor": next_cursor,
                "timbro_received_sync_source_connection_id": company.timbro_source_connection_id or False,
                "timbro_received_sync_environment": company.timbro_environment,
                "timbro_received_sync_state": "ready",
                "timbro_received_last_sync_at": fields.Datetime.now(),
                "timbro_received_sync_error": False,
            }
        )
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
            raise LeaseLost("received-document lease lost")

    def _finish_hydration(self, token, state, **values):
        values.update(
            {
                "hydration_state": state,
                "hydration_resume_state": False if state == "ready" else values.get("hydration_resume_state"),
                "lease_token": False,
                "lease_until": False,
                "last_error_code": False,
                "last_error_message": False,
                "next_attempt_at": False if state == "ready" else values.get("next_attempt_at"),
            }
        )
        self._fenced_write(token, values)

    def _fenced_write(self, token, values):
        values = {key: (None if value is False else value) for key, value in values.items()}
        self.env.cr.execute(
            f"UPDATE {self._table} SET {', '.join(f'{key} = %s' for key in values)} "
            "WHERE id = %s AND hydration_state = 'processing' AND lease_token = %s AND lease_until > %s",
            (*values.values(), self.id, token, fields.Datetime.now()),
        )
        if self.env.cr.rowcount != 1:
            raise LeaseLost("received-document lease lost")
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
                    resource = client.retrieve_received_document(self.fiscal_reception_id)
                    values = self._summary_values(self.company_id, resource)
                    expected_digest = str(resource.get("receivedXmlSha256") or "")
                    if not re.fullmatch(r"[0-9a-f]{64}", expected_digest):
                        raise TimbroHttpError(
                            "received_document_digest_invalid",
                            "Timbro envió una huella de comprobante que Odoo no reconoce",
                            retryable=True,
                            action="Lo intentaremos otra vez automáticamente.",
                        )
                    self._assert_lease(token)
                    self._finish_hydration(
                        token,
                        "artifact_pending",
                        expected_xml_sha256=expected_digest,
                        not_received_reason=resource.get("notReceivedReason") or False,
                        next_attempt_at=fields.Datetime.now(),
                        **{
                            key: value
                            for key, value in values.items()
                            if key not in {"company_id", "fiscal_reception_id"}
                        },
                    )
                    return
                if stage != "artifact_pending":
                    raise TimbroHttpError(
                        "received_document_state_invalid",
                        "El comprobante quedó en un paso desconocido",
                        retryable=False,
                        action="Revisa el comprobante.",
                    )
                if self.reception_state != "received":
                    self._assert_lease(token)
                    self._finish_hydration(token, "ready")
                    return
                artifact = client.received_document_artifact(self.fiscal_reception_id)
                if artifact.sha256 != self.expected_xml_sha256:
                    raise TimbroHttpError(
                        "received_document_projection_mismatch",
                        "El XML recibido no coincide con su huella",
                        retryable=True,
                        action="Lo intentaremos otra vez automáticamente.",
                    )
                snapshot = parse_received_ecf(artifact.content)
                self._validate_xml_identity(snapshot)
                self._assert_lease(token)
                attachment = self._archive_xml(artifact)
                currency = self.env["res.currency"].search([("name", "=", snapshot["currency"])], limit=1)
                if not currency:
                    raise ReceivedXmlError(
                        "currency_missing",
                        f"Activa la moneda {snapshot['currency']} en Odoo para importar este comprobante",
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
                if (
                    self.partner_id
                    and self.line_ids
                    and all(line.mapping_state == "ready" for line in self.line_ids.filtered("include_in_bill"))
                ):
                    try:
                        self.action_create_vendor_bill()
                    except UserError as error:
                        self.sudo().with_context(**{_INTERNAL: True}).write(
                            {
                                "last_error_code": "vendor_bill_review_required",
                                "last_error_message": str(error),
                            }
                        )
        except (TimbroHttpError, ReceivedXmlError) as error:
            retryable = isinstance(error, TimbroHttpError) and error.retryable
            error_message = str(error)
            if isinstance(error, ReceivedXmlError) and error.code == "item_codes_invalid":
                error_message = self.env._("The signed e-CF item-code table is invalid.")
            try:
                self._fenced_write(
                    token,
                    {
                        "hydration_state": "retry" if retryable else "action_required",
                        "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count)
                        if retryable
                        else False,
                        "lease_token": False,
                        "lease_until": False,
                        "last_error_code": error.code,
                        "last_error_message": error_message,
                    },
                )
            except LeaseLost:
                return
        except LeaseLost:
            return
        except Exception:
            _logger.exception("Unexpected received-document hydration failure for %s", self.id)
            try:
                self._fenced_write(
                    token,
                    {
                        "hydration_state": "retry",
                        "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count),
                        "lease_token": False,
                        "lease_until": False,
                        "last_error_code": "received_document_worker_failure",
                        "last_error_message": self.env._(
                            "Algo falló al descargar el comprobante; lo intentaremos otra vez automáticamente."
                        ),
                    },
                )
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
                "El XML firmado no coincide con el comprobante que registró Timbro",
            )

    def _archive_xml(self, artifact):
        self.ensure_one()
        artifact_id = f"received-document:{self.environment}:{self.fiscal_reception_id}"
        existing = (
            self.env["ir.attachment"]
            .sudo()
            .search(
                [
                    ("company_id", "=", self.company_id.id),
                    ("timbro_artifact_id", "=", artifact_id),
                ],
                limit=1,
            )
        )
        if existing:
            if (
                existing.res_model != self._name
                or existing.res_id != self.id
                or existing.timbro_artifact_kind != "received_signed_document"
                or existing.timbro_artifact_sha256 != artifact.sha256
            ):
                raise TimbroHttpError(
                    "received_document_artifact_identity_conflict",
                    "El XML guardado de este comprobante no coincide con el que envió Timbro",
                    retryable=False,
                    action="Revisa el XML adjunto y el comprobante en Timbro.",
                )
            return existing
        values = {
            "name": self.env["ir.attachment"]._timbro_safe_artifact_name(
                self.fiscal_reception_id, "received signed document", artifact.media_type
            ),
            "type": "binary",
            "raw": artifact.content,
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
                return (
                    self.env["ir.attachment"].sudo().with_context(l10n_do_timbro_internal_artifact=True).create(values)
                )
        except IntegrityError as exc:
            existing = (
                self.env["ir.attachment"]
                .sudo()
                .search(
                    [
                        ("company_id", "=", self.company_id.id),
                        ("timbro_artifact_id", "=", artifact_id),
                    ],
                    limit=1,
                )
            )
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
                    "El XML guardado de este comprobante no coincide con el que envió Timbro",
                    retryable=False,
                    action="Revisa el XML adjunto y el comprobante en Timbro.",
                ) from exc
            raise

    def _line_values(self, item, currency):
        return {
            "line_number": item["line_number"],
            "item_code": item["item_code"] or False,
            "item_codes": item.get("item_codes") or [],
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
        companies = (
            self.env["res.company"]
            .sudo()
            .search(
                [
                    ("timbro_connection_state", "=", "connected"),
                ]
            )
        )
        for company in companies:
            try:
                with self.env.cr.savepoint():
                    self._sync_company_page(company)
            except TimbroHttpError as error:
                company.with_context(l10n_do_timbro_connection_internal=True).write(
                    {
                        "timbro_received_sync_state": "action_required" if not error.retryable else "retry",
                        "timbro_received_sync_error": str(error),
                    }
                )
            except Exception:
                _logger.exception("Unexpected received-document page failure for company %s", company.id)
                company.with_context(l10n_do_timbro_connection_internal=True).write(
                    {
                        "timbro_received_sync_state": "retry",
                        "timbro_received_sync_error": self.env._(
                            "Algo falló al traer los comprobantes recibidos; lo intentaremos otra vez automáticamente."
                        ),
                    }
                )
            if not self.env["ir.cron"]._commit_progress(1):
                return True
        for _index in range(hydration_limit):
            record = self._claim_hydration()
            if not record:
                break
            self.env["ir.cron"]._commit_progress()
            record._hydrate_claimed()
            if not self.env["ir.cron"]._commit_progress(1):
                return True
        self.env["l10n_do_timbro.received_response_outbox"]._cron_drain()
        return True

    def action_sync_now(self):
        if not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(
                self.env._("Solo un administrador de contabilidad puede traer los comprobantes recibidos.")
            )
        self._sync_company_page(self.env.company)
        return {"type": "ir.actions.client", "tag": "reload"}

    def action_retry_hydration(self):
        for record in self:
            if record.hydration_state != "action_required" or not record.hydration_resume_state:
                raise UserError(self.env._("Este comprobante no tiene nada pendiente que intentar otra vez."))
            if (
                record.company_id.timbro_connection_state != "connected"
                or record.environment != record.company_id.timbro_environment
                or record.source_connection_id != record.company_id.timbro_source_connection_id
            ):
                raise UserError(
                    self.env._(
                        "Este comprobante es de otra conexión con Timbro; conéctate otra vez con la "
                        "misma clave para continuar."
                    )
                )
            record.sudo().with_context(**{_INTERNAL: True}).write(
                {
                    "hydration_state": record.hydration_resume_state,
                    "next_attempt_at": fields.Datetime.now(),
                    "last_error_code": False,
                    "last_error_message": False,
                }
            )
        return True

    def action_open_xml(self):
        self.ensure_one()
        if not self.xml_attachment_id:
            raise UserError(self.env._("El XML firmado todavía no está disponible."))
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
            raise UserError(self.env._("%(message)s. %(action)s", message=str(error), action=error.action)) from error
        self.env.cr.execute(f"SELECT id FROM {self._table} WHERE id = %s FOR UPDATE", (self.id,))
        self.invalidate_recordset(["response_status", "response_outbox_id"])
        if self.reception_state != "received" or self.hydration_state != "ready":
            raise UserError(self.env._("Espera a que el comprobante esté listo para revisar."))
        if self.response_status != "pending":
            raise UserError(self.env._("Ya decidiste sobre este comprobante."))
        motive = (self.response_motive_draft or "").strip() if decision == "rejected" else False
        if decision == "rejected" and not motive:
            raise ValidationError(self.env._("Escribe el motivo del rechazo."))
        if motive and (len(motive) > 250 or _XML_10_FORBIDDEN.search(motive)):
            raise ValidationError(
                self.env._("El motivo del rechazo admite hasta 250 caracteres, sin caracteres de control.")
            )
        outbox = self.env["l10n_do_timbro.received_response_outbox"]._create_for_document(self, decision, motive)
        self.sudo().with_context(**{_INTERNAL: True}).write({"response_outbox_id": outbox.id})
        return True

    def action_accept(self):
        return self._queue_response("accepted")

    def action_reject(self):
        return self._queue_response("rejected")

    def action_retry_response(self):
        self.ensure_one()
        if not self.response_outbox_id:
            raise UserError(self.env._("Este comprobante no tiene una respuesta pendiente."))
        self.response_outbox_id._retry_blocked()
        return True

    def _validate_supplier_issuer_identity(self):
        self.ensure_one()
        supplier = self.partner_id.commercial_partner_id
        issuer_tax_id = _digits(self.issuer_tax_id)
        supplier_tax_id = _digits(supplier.vat)
        if not issuer_tax_id or supplier_tax_id != issuer_tax_id:
            raise ValidationError(
                self.env._(
                    "The supplier tax ID does not match this e-CF. Select the supplier identified in the document."
                )
            )
        return supplier

    def _validate_vendor_bill_creation(self, included):
        self.ensure_one()
        self._vendor_bill_move_type()
        if self.hydration_state != "ready" or self.reception_state != "received":
            raise UserError(self.env._("Espera a que el comprobante esté listo."))
        if not self.partner_id:
            raise ValidationError(self.env._("Elige el proveedor antes de crear la factura."))
        if self.document_type != "34":
            self._validate_supplier_issuer_identity()
        included = self.line_ids.filtered("include_in_bill")
        if not included:
            raise ValidationError(self.env._("El comprobante no tiene líneas facturables."))
        blockers = included.filtered(lambda line: not line.account_id or line.mapping_state != "ready")
        if blockers:
            raise ValidationError(self.env._("Elige la cuenta de gasto y los impuestos de cada línea facturable."))
        if self.company_id.currency_id != self.env.ref("base.DOP"):
            raise ValidationError(
                self.env._(
                    "La moneda de tu negocio debe ser el peso dominicano (DOP) para usar la tasa de cambio firmada."
                )
            )
        if any(
            Decimal(value or "0")
            for value in (
                self.itbis_withheld_text,
                self.isr_withheld_text,
            )
        ) or any(
            Decimal(line.itbis_withheld_text or "0") or Decimal(line.isr_withheld_text or "0") for line in included
        ):
            raise ValidationError(
                self.env._("Este comprobante tiene retenciones; Odoo todavía no puede crear su factura de proveedor.")
            )
        if Decimal(self.additional_tax_amount_text or "0") or any(line.additional_tax_codes for line in included):
            raise ValidationError(
                self.env._(
                    "Este comprobante tiene impuestos adicionales; Odoo todavía no puede crear su factura de proveedor."
                )
            )

    def _prepare_vendor_bill_line_values(self, source_line):
        self.ensure_one()
        return source_line._bill_line_values()

    def _vendor_bill_move_type(self):
        self.ensure_one()
        move_type = _VENDOR_BILL_MOVE_TYPES.get(self.document_type)
        if not move_type:
            raise ValidationError(
                self.env._(
                    "Un comprobante E%(document_type)s no se puede convertir en factura de proveedor.",
                    document_type=self.document_type,
                )
            )
        return move_type

    def _resolve_modified_vendor_bill(self):
        self.ensure_one()
        modified_number = (self.modified_fiscal_number or "").strip()
        if not modified_number:
            raise ValidationError(
                self.env._(
                    "El e-CF E34 no indica el e-NCF modificado. Revisa el XML con el proveedor "
                    "antes de crear la nota de crédito."
                )
            )
        if not self.partner_id:
            raise ValidationError(self.env._("Elige el proveedor del e-CF antes de crear la nota de crédito."))
        if not self.currency_id:
            raise ValidationError(
                self.env._(
                    "El e-CF no indica una moneda válida. Revisa el documento recibido antes de crear "
                    "la nota de crédito."
                )
            )

        supplier = self._validate_supplier_issuer_identity()

        originals = (
            self.env["account.move"]
            .with_company(self.company_id)
            .search(
                [
                    ("company_id", "=", self.company_id.id),
                    ("partner_id.commercial_partner_id", "=", supplier.id),
                    ("move_type", "=", "in_invoice"),
                    "|",
                    ("ref", "=", modified_number),
                    "&",
                    ("name", "=", f"{modified_number[:3]} {modified_number[3:]}"),
                    ("l10n_latam_document_type_id.doc_code_prefix", "=", modified_number[:3]),
                ],
                limit=2,
            )
        )
        if not originals:
            raise ValidationError(
                self.env._(
                    "No se encontró la factura de proveedor %(number)s para este negocio y proveedor. "
                    "Verifica el e-NCF, el negocio y el proveedor asignado antes de crear la nota de crédito.",
                    number=modified_number,
                )
            )
        if len(originals) > 1:
            raise ValidationError(
                self.env._(
                    "Hay varias facturas de proveedor de este negocio y proveedor con el e-NCF %(number)s. "
                    "Revisa los duplicados antes de crear la nota de crédito.",
                    number=modified_number,
                )
            )

        original = originals
        if original.state != "posted":
            raise ValidationError(
                self.env._(
                    "La factura de proveedor %(number)s debe estar publicada antes de crear la nota de crédito.",
                    number=modified_number,
                )
            )
        if original.currency_id != self.currency_id:
            raise ValidationError(
                self.env._(
                    "La moneda del e-CF E34 debe coincidir con la factura de proveedor %(number)s.",
                    number=modified_number,
                )
            )
        return original

    def _prepare_vendor_bill_values(self, included):
        self.ensure_one()
        move_type = self._vendor_bill_move_type()
        document_type = self.env["l10n_latam.document.type"]._timbro_for_code(self.document_type)
        values = {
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
            "invoice_line_ids": [Command.create(self._prepare_vendor_bill_line_values(line)) for line in included],
        }
        if move_type == "in_refund":
            values["reversed_entry_id"] = self._resolve_modified_vendor_bill().id
        return values

    def _validate_and_link_vendor_bill(self, move, included):
        self.ensure_one()
        move_lines = move.invoice_line_ids.filtered(lambda line: line.display_type == "product")
        if len(move_lines) != len(included):
            raise ValidationError(self.env._("La factura en borrador no conservó todas las líneas del comprobante."))
        move_lines_by_sequence = {line.sequence: line for line in move_lines}
        if len(move_lines_by_sequence) != len(move_lines):
            raise ValidationError(self.env._("No se pudo relacionar cada línea de la factura con el comprobante."))
        for source_line in included:
            move_line = move_lines_by_sequence.get(source_line.line_number)
            if not move_line:
                raise ValidationError(
                    self.env._("Una línea de la factura en borrador perdió su relación con el comprobante.")
                )
            projected = move_line.price_total if self.tax_included else move_line.price_subtotal
            if not self.currency_id.is_zero(float(Decimal(str(projected)) - Decimal(source_line.amount_text))):
                raise ValidationError(
                    self.env._(
                        "Una línea de la factura no coincide con el monto firmado; revisa sus impuestos y su descuento."
                    )
                )
            move_line.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
                {
                    "timbro_received_document_line_id": source_line.id,
                }
            )
        difference = Decimal(str(move.amount_total)) - Decimal(self.total_amount_text)
        if not self.currency_id.is_zero(float(difference)):
            raise ValidationError(
                self.env._(
                    "El total de la factura no coincide con el comprobante firmado; revisa impuestos, "
                    "descuentos, recargos y retenciones."
                )
            )
        move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_received_document_id": self.id,
            }
        )

    def action_create_vendor_bill(self):
        self.ensure_one()
        self.check_access("read")
        self.env.cr.execute(f"SELECT id FROM {self._table} WHERE id = %s FOR UPDATE", (self.id,))
        self.invalidate_recordset(["vendor_bill_ids"])
        if self.vendor_bill_id:
            return self._open_vendor_bill()
        included = self.line_ids.filtered("include_in_bill")
        self._validate_vendor_bill_creation(included)
        with self.env.cr.savepoint():
            move = (
                self.env["account.move"]
                .with_company(self.company_id)
                .create(self._prepare_vendor_bill_values(included))
            )
            self._validate_and_link_vendor_bill(move, included)
        self.invalidate_recordset(["vendor_bill_ids", "vendor_bill_id"])
        if self.last_error_code == "vendor_bill_review_required":
            self.sudo().with_context(**{_INTERNAL: True}).write({"last_error_code": False, "last_error_message": False})
        return self._open_vendor_bill()

    def _open_vendor_bill(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Factura de proveedor"),
            "res_model": "account.move",
            "res_id": self.vendor_bill_id.id,
            "view_mode": "form",
            "target": "current",
        }

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging
import re
import uuid

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import config
from timbro_invoices import APIConnectionError, AuthenticationError, PermissionDeniedError, ServerError, TimbroError

from .billing_key_format import is_billing_key
from .client import TimbroClient, TimbroRefusal, error_text
from .l10n_latam_document_type import DOCUMENT_TYPE_NAMES
from .readiness_projection import normalize_readiness

CONFLICTING_EINVOICE_MODULES = ("l10n_do_edi", "l10n_do_ecf_invoicing", "l10n_do_accounting")
TIMBRO_ORIGIN = "https://stamp.timbro.do"
TIMBRO_WORKSPACE_URL = "https://app.timbro.do"
CONNECTION_HOLD_CODE = "connection_not_ready"
ENVIRONMENTS = [("sandbox", "Pruebas"), ("certification", "Certificación"), ("production", "En vivo")]
SETUP_STATES = [
    ("unsupported", "No disponible"),
    ("conflict", "Otro módulo instalado"),
    ("rnc_missing", "Falta el RNC"),
    ("not_connected", "Sin conectar"),
    ("database_copy", "Copia de la base de datos"),
    ("key_rejected", "Clave rechazada"),
    ("issuer_mismatch", "Clave de otro negocio"),
    ("action_required", "Requiere atención"),
    ("ready", "Listo"),
]
CONNECTION_INTERNAL = "l10n_do_timbro_connection_internal"
_logger = logging.getLogger(__name__)


def timbro_origin():
    return config.get("l10n_do_timbro_origin") or TIMBRO_ORIGIN


class ResCompany(models.Model):
    _inherit = "res.company"

    timbro_source_connection_id = fields.Char(
        string="Identificador de la conexión",
        readonly=True,
        copy=False,
    )
    timbro_environment = fields.Selection(
        ENVIRONMENTS,
        string="Ambiente",
        readonly=True,
        copy=False,
    )
    timbro_database_uuid = fields.Char(
        string="Base de datos conectada",
        readonly=True,
        copy=False,
    )
    timbro_connection_state = fields.Selection(
        [
            ("not_connected", "Sin conectar"),
            ("connected", "Conectado"),
            ("key_rejected", "Clave rechazada"),
        ],
        string="Conexión con Timbro",
        default="not_connected",
        required=True,
        readonly=True,
        copy=False,
    )
    timbro_readiness_message = fields.Text(string="Estado de la facturación", readonly=True, copy=False)
    timbro_last_checked_at = fields.Datetime(string="Última revisión", readonly=True, copy=False)
    timbro_legal_issuer_id = fields.Char(string="Emisor en Timbro", readonly=True, copy=False)
    timbro_issuer_tax_id = fields.Char(string="RNC del emisor en Timbro", readonly=True, copy=False)
    timbro_custody_readiness_state = fields.Selection(
        [
            ("unknown", "Sin revisar"),
            ("not_configured", "Sin certificado"),
            ("awaiting_certificate_registration", "Esperando el certificado"),
            ("unobserved", "Sin revisión reciente"),
            ("ready", "Listo"),
            ("unavailable", "No disponible"),
        ],
        string="Certificado de firma",
        default="unknown",
        readonly=True,
        copy=False,
    )
    timbro_fiscal_readiness_state = fields.Selection(
        [
            ("unknown", "Sin revisar"),
            ("not_ready", "No listo"),
            ("ready", "Listo"),
            ("action_required", "Requiere atención"),
        ],
        string="Facturación electrónica",
        default="unknown",
        readonly=True,
        copy=False,
    )
    timbro_received_sync_cursor = fields.Char(string="Cursor de comprobantes recibidos", readonly=True, copy=False)
    timbro_received_sync_source_connection_id = fields.Char(
        string="Conexión de comprobantes recibidos", readonly=True, copy=False
    )
    timbro_received_sync_environment = fields.Selection(
        ENVIRONMENTS,
        string="Ambiente de comprobantes recibidos",
        readonly=True,
        copy=False,
    )
    timbro_received_sync_state = fields.Selection(
        [
            ("not_started", "Sin sincronizar"),
            ("ready", "Sincronizado"),
            ("retry", "Esperando otro intento"),
            ("action_required", "Requiere atención"),
        ],
        string="Comprobantes recibidos",
        default="not_started",
        readonly=True,
        copy=False,
    )
    timbro_received_last_sync_at = fields.Datetime(
        string="Última sincronización de recibidos", readonly=True, copy=False
    )
    timbro_received_sync_error = fields.Text(string="Problema con los recibidos", readonly=True, copy=False)
    timbro_numbering_mode = fields.Selection(
        [("central", "Timbro asigna los números"), ("external", "Uso mi propia numeración (avanzado)")],
        string="Numeración de comprobantes",
        default="central",
        required=True,
        help="Timbro asigna cada e-NCF. Usa tu propia numeración solo si tienes un rango de la DGII "
        "exclusivo para Odoo.",
    )
    timbro_numbering_readiness_ids = fields.One2many(
        "l10n_do_timbro.numbering_readiness",
        "company_id",
        string="Rangos de numeración",
        readonly=True,
        copy=False,
    )
    timbro_conflict_message = fields.Char(compute="_compute_timbro_conflict_message")
    timbro_setup_state = fields.Selection(
        SETUP_STATES, string="Estado de la facturación electrónica", compute="_compute_timbro_setup"
    )
    timbro_setup_heading = fields.Char(compute="_compute_timbro_setup")
    timbro_setup_help = fields.Text(compute="_compute_timbro_setup")

    def _compute_timbro_conflict_message(self):
        module = (
            self.env["ir.module.module"]
            .sudo()
            .search(
                [
                    ("name", "in", CONFLICTING_EINVOICE_MODULES),
                    ("state", "in", ("installed", "to upgrade")),
                ],
                limit=1,
            )
        )
        message = module and self.env._(
            "Hay otro módulo de facturación electrónica instalado (%(module)s); desinstálalo antes de "
            "conectar Timbro para no enviar cada factura dos veces.",
            module=module.shortdesc or module.name,
        )
        for company in self:
            company.timbro_conflict_message = message or False

    @api.depends(
        "account_fiscal_country_id",
        "currency_id",
        "vat",
        "timbro_connection_state",
        "timbro_database_uuid",
        "timbro_environment",
        "timbro_fiscal_readiness_state",
        "timbro_readiness_message",
        "timbro_issuer_tax_id",
    )
    def _compute_timbro_setup(self):
        for company in self:
            state = company._timbro_setup_state_value()
            heading, help_text = company._timbro_setup_copy(state)
            company.timbro_setup_state = state
            company.timbro_setup_heading = heading
            company.timbro_setup_help = help_text

    def _timbro_setup_state_value(self):
        self.ensure_one()
        if self.account_fiscal_country_id.code != "DO" or self.currency_id.name != "DOP":
            return "unsupported"
        if self.timbro_conflict_message:
            return "conflict"
        if not self.vat:
            return "rnc_missing"
        if self.timbro_connection_state == "not_connected":
            return "not_connected"
        if self._timbro_is_database_copy():
            return "database_copy"
        if self.timbro_connection_state == "key_rejected":
            return "key_rejected"
        if self._timbro_issuer_mismatch():
            return "issuer_mismatch"
        if self.timbro_fiscal_readiness_state == "ready":
            return "ready"
        return "action_required"

    def _timbro_setup_copy(self, state):
        if state == "unsupported":
            return (
                self.env._(
                    "Timbro solo factura para negocios de la República Dominicana que facturan en pesos dominicanos"
                ),
                self.env._(
                    "Para usar Timbro, el país fiscal de tu negocio debe ser República Dominicana "
                    "y su moneda, el peso dominicano (DOP)."
                ),
            )
        if state == "conflict":
            return self.env._("Hay otro módulo de facturación electrónica"), self.timbro_conflict_message
        if state == "rnc_missing":
            return (
                self.env._("¿Cuál es el RNC de tu negocio?"),
                self.env._("Escríbelo como aparece en la DGII, sin guiones."),
            )
        if state == "not_connected":
            return (
                self.env._("Pega tu clave de facturación"),
                self.env._(
                    "Cuando la DGII acepte tu factura de prueba, el propietario del negocio la crea en "
                    "Timbro (%(url)s), en Configuración del negocio › Clave de facturación.",
                    url=TIMBRO_WORKSPACE_URL,
                ),
            )
        if state == "database_copy":
            return (
                self.env._("Esta base de datos es una copia"),
                self.env._(
                    "Esta copia no envía facturas a Timbro. Para usarla, crea otra clave de facturación "
                    "en Timbro y pégala aquí. Si creas otra clave, la base de datos original deja de "
                    "enviar facturas hasta que pegues la nueva también allí."
                ),
            )
        if state == "key_rejected":
            return (
                self.env._("Timbro no acepta tu clave de facturación"),
                self.env._(
                    "Crea una clave nueva en Timbro, en Configuración del negocio › Clave de facturación, "
                    "y pégala aquí."
                ),
            )
        if state == "issuer_mismatch":
            return (
                self.env._("La clave de facturación es de otro negocio")
                if self.timbro_issuer_tax_id
                else self.env._("Revisa tu clave de facturación"),
                self._timbro_issuer_mismatch_message(self.timbro_issuer_tax_id),
            )
        if state == "ready":
            return (
                self.env._("Listo para facturar en pruebas"),
                self.env._(
                    "%(readiness)s. Tus facturas van al ambiente de pruebas de la DGII (TesteCF) "
                    "y no tienen valor fiscal.",
                    readiness=self.timbro_readiness_message,
                ),
            )
        return (
            self.timbro_readiness_message or self.env._("Revisa tu configuración en Timbro"),
            self.env._("Termínalo en Timbro y luego pulsa «Revisar ahora»."),
        )

    def _timbro_can_issue(self, document_code):
        self.ensure_one()
        if self.timbro_fiscal_readiness_state != "ready":
            return False
        if self.timbro_numbering_mode == "external":
            return True
        return any(
            row.document_type == document_code and row.status == "ready"
            for row in self.sudo().timbro_numbering_readiness_ids
        )

    def _timbro_company_tax_id(self):
        self.ensure_one()
        return re.sub(r"\D", "", self.vat or "")

    def _timbro_issuer_mismatch(self):
        self.ensure_one()
        return (
            self.timbro_connection_state != "not_connected"
            and (self.timbro_issuer_tax_id or "") != self._timbro_company_tax_id()
        )

    def _timbro_issuer_mismatch_message(self, issuer_tax_id):
        self.ensure_one()
        if not issuer_tax_id:
            return self.env._(
                "Odoo todavía no sabe de qué negocio es la clave. Pulsa «Revisar ahora» para confirmarlo con Timbro."
            )
        return self.env._(
            "La clave es del negocio con RNC %(issuer)s y tu compañía tiene el RNC %(company)s. "
            "Corrige el RNC o pega una clave del negocio con RNC %(company)s.",
            issuer=issuer_tax_id,
            company=self._timbro_company_tax_id(),
        )

    def _timbro_current_database_uuid(self):
        return self.env["ir.config_parameter"].sudo().get_str("database.uuid")

    def _timbro_is_database_copy(self):
        self.ensure_one()
        return (
            self.timbro_connection_state != "not_connected"
            and self.timbro_database_uuid != self._timbro_current_database_uuid()
        )

    def _timbro_sending_blocker(self):
        """Return why this company cannot send to Timbro now, or False."""
        self.ensure_one()
        blocker = self._timbro_connection_blocker()
        if blocker:
            return blocker
        if self._timbro_issuer_mismatch():
            return self._timbro_issuer_mismatch_message(self.timbro_issuer_tax_id)
        return False

    def _timbro_connection_blocker(self):
        """Return why this company cannot call Timbro at all, or False."""
        self.ensure_one()
        if self.timbro_conflict_message:
            return self.timbro_conflict_message
        if self.timbro_connection_state == "not_connected":
            return self.env._("Conecta Odoo con Timbro en Facturación › Configuración › Ajustes.")
        if self._timbro_is_database_copy():
            return self.env._(
                "Esta base de datos es una copia y no envía facturas. Conéctala en "
                "Facturación › Configuración › Ajustes."
            )
        if self.timbro_connection_state == "key_rejected":
            return self.env._(
                "Timbro no acepta tu clave de facturación. Pega una nueva en Facturación › Configuración › Ajustes."
            )
        return False

    def _timbro_billing_key(self):
        self.ensure_one()
        return self.env["l10n_do_timbro.billing_key"].sudo().search([("company_id", "=", self.id)], limit=1).secret

    @api.model
    def _timbro_new_client(self, key):
        return TimbroClient(timbro_origin(), key)

    def _timbro_source_namespace(self):
        self.ensure_one()
        return {
            "source_connection_id": self.timbro_source_connection_id,
            "environment": self.timbro_environment,
            "service_origin": timbro_origin().rstrip("/"),
        }

    def _timbro_client(self):
        self.ensure_one()
        return self._timbro_client_unless(self._timbro_sending_blocker())

    def _timbro_readiness_client(self):
        self.ensure_one()
        return self._timbro_client_unless(self._timbro_connection_blocker())

    def _timbro_client_unless(self, blocker):
        key = self._timbro_billing_key()
        if blocker or not key:
            raise self._timbro_connection_hold(blocker or self.env._("Falta la clave de facturación"))
        return self._timbro_new_client(key)

    def _timbro_connection_hold(self, reason):
        return TimbroRefusal(
            CONNECTION_HOLD_CODE,
            reason,
            retryable=True,
            action=self.env._("Odoo la envía cuando la conexión con Timbro vuelva a estar lista."),
        )

    @api.model
    def _timbro_sendable_company_ids(self):
        companies = self.sudo().search([("timbro_connection_state", "=", "connected")])
        return [company.id for company in companies if not company._timbro_sending_blocker()]

    def _timbro_mark_key_rejected(self):
        self.ensure_one()
        self.sudo().with_context(**{CONNECTION_INTERNAL: True}).write(
            {
                "timbro_connection_state": "key_rejected",
                "timbro_fiscal_readiness_state": "action_required",
                "timbro_readiness_message": self.env._("Timbro no acepta tu clave de facturación"),
                "timbro_last_checked_at": fields.Datetime.now(),
            }
        )

    def _timbro_release_held_work(self):
        self.ensure_one()
        held = (
            self.env["l10n_do_timbro.outbox"]
            .sudo()
            .search(
                [
                    ("company_id", "=", self.id),
                    ("state", "=", "retry"),
                    ("last_error_code", "=", CONNECTION_HOLD_CODE),
                ]
            )
        )
        if held:
            held.with_context(timbro_internal_outbox=True).write(
                {
                    "state": "pending",
                    "next_attempt_at": fields.Datetime.now(),
                }
            )

    def _timbro_installation_identity(self):
        self.ensure_one()
        blocker = self._timbro_sending_blocker()
        if blocker:
            raise UserError(blocker)
        return self.timbro_database_uuid

    def _timbro_assert_administrator(self):
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(self.env._("Solo un administrador de Odoo puede cambiar la conexión con Timbro."))

    def write(self, values):
        values = dict(values)
        previous_source_connections = {company.id: company.timbro_source_connection_id for company in self}
        system_managed = {
            "timbro_source_connection_id",
            "timbro_environment",
            "timbro_database_uuid",
            "timbro_connection_state",
            "timbro_readiness_message",
            "timbro_last_checked_at",
            "timbro_legal_issuer_id",
            "timbro_issuer_tax_id",
            "timbro_custody_readiness_state",
            "timbro_fiscal_readiness_state",
            "timbro_received_sync_cursor",
            "timbro_received_sync_source_connection_id",
            "timbro_received_sync_environment",
            "timbro_received_sync_state",
            "timbro_received_last_sync_at",
            "timbro_received_sync_error",
        }.intersection(values)
        internal = self.env.context.get(CONNECTION_INTERNAL)
        if system_managed and not internal:
            raise UserError(
                self.env._("La conexión con Timbro solo se cambia desde Facturación › Configuración › Ajustes.")
            )
        if "timbro_source_connection_id" in values and any(
            values["timbro_source_connection_id"] != company.timbro_source_connection_id for company in self
        ):
            values.setdefault("timbro_legal_issuer_id", False)
            values.setdefault("timbro_issuer_tax_id", False)
            values.setdefault("timbro_custody_readiness_state", "unknown")
            values.setdefault("timbro_fiscal_readiness_state", "unknown")
            values.setdefault("timbro_readiness_message", False)
            values.setdefault("timbro_last_checked_at", False)
        result = super().write(values)
        if "timbro_source_connection_id" in values:
            for company in self:
                previous = previous_source_connections[company.id]
                if previous != company.timbro_source_connection_id:
                    company.timbro_numbering_readiness_ids.sudo().with_context(
                        l10n_do_timbro_readiness_internal=True
                    ).unlink()
                if previous and previous != company.timbro_source_connection_id:
                    company._timbro_quarantine_replaced_received_work(previous)
        return result

    def _timbro_quarantine_replaced_received_work(self, previous_source_connection_id):
        self.ensure_one()
        message = self.env._(
            "Este trabajo pertenece a una conexión con Timbro que ya no está activa; revísalo antes de continuar."
        )
        documents = (
            self.env["l10n_do_timbro.received_document"]
            .sudo()
            .search(
                [
                    ("company_id", "=", self.id),
                    ("source_connection_id", "=", previous_source_connection_id),
                    ("hydration_state", "in", ("metadata_pending", "artifact_pending", "retry", "processing")),
                ]
            )
        )
        if documents:
            documents.with_context(l10n_do_timbro_received_internal=True).write(
                {
                    "hydration_state": "action_required",
                    "next_attempt_at": False,
                    "lease_token": False,
                    "lease_until": False,
                    "last_error_code": "received_document_source_connection_changed",
                    "last_error_message": message,
                }
            )
        responses = (
            self.env["l10n_do_timbro.received_response_outbox"]
            .sudo()
            .search(
                [
                    ("company_id", "=", self.id),
                    ("source_connection_id", "=", previous_source_connection_id),
                    ("state", "in", ("pending", "retry", "processing")),
                ]
            )
        )
        if responses:
            responses.with_context(l10n_do_timbro_received_internal=True).write(
                {
                    "state": "blocked",
                    "next_attempt_at": False,
                    "lease_token": False,
                    "lease_until": False,
                    "last_error_code": "received_document_source_connection_changed",
                    "last_error_message": message,
                }
            )

    def _timbro_connect(self, key):
        """Connect this company with a pasted Clave de facturación."""
        self.ensure_one()
        self._timbro_assert_administrator()
        state = self._timbro_setup_state_value()
        if state == "unsupported":
            raise UserError(self._timbro_setup_copy(state)[0])
        if state == "conflict":
            raise UserError(self.timbro_conflict_message)
        if state == "rnc_missing":
            raise UserError(self.env._("Escribe el RNC de tu negocio antes de conectar Timbro."))
        key = (key or "").strip()
        if not is_billing_key(key):
            raise UserError(
                self.env._("Esa no es una clave de facturación completa. Cópiala otra vez completa desde Timbro.")
            )
        try:
            client = self._timbro_new_client(key)
            numbering = client.numbering_readiness()
            custody = client.certificate_custody_readiness()
            source_connection_id = str(uuid.UUID(str(numbering.get("source_connection_id"))))
            projection = normalize_readiness(
                numbering,
                custody,
                source_connection_id=source_connection_id,
                environment="sandbox",
            )
        except TimbroError as error:
            raise UserError(self._timbro_call_error_message(error, connecting=True)) from error
        except (AttributeError, TypeError, ValueError) as error:
            raise UserError(
                self.env._(
                    "Timbro envió una respuesta que Odoo no reconoce. Inténtalo otra vez; si se repite, escríbenos."
                )
            ) from error
        if projection["issuer_tax_id"] != self._timbro_company_tax_id():
            raise UserError(self._timbro_issuer_mismatch_message(projection["issuer_tax_id"]))

        Key = self.env["l10n_do_timbro.billing_key"].sudo()
        Key.search([("company_id", "=", self.id)]).unlink()
        Key.create({"company_id": self.id, "secret": key})
        self.sudo().with_context(**{CONNECTION_INTERNAL: True}).write(
            {
                "timbro_source_connection_id": source_connection_id,
                "timbro_environment": "sandbox",
                "timbro_database_uuid": self._timbro_current_database_uuid(),
                "timbro_connection_state": "connected",
            }
        )
        self._timbro_apply_readiness(projection)
        self._timbro_release_held_work()
        self.env["l10n_do_timbro.webhook_binding"]._ensure_for_company(self, custody)
        return True

    def _timbro_call_error_message(self, error, *, connecting=False):
        if not isinstance(error, TimbroRefusal):
            _logger.warning("Timbro readiness call failed for company %s: %s", self.id, error)
        if isinstance(error, (AuthenticationError, PermissionDeniedError)):
            return self.env._(
                "Timbro no acepta esta clave de facturación. Revisa que la copiaste completa "
                "o crea una nueva en Timbro."
            )
        if isinstance(error, (APIConnectionError, ServerError)):
            return self.env._(
                "No pudimos comunicarnos con Timbro. Revisa la conexión a Internet de Odoo e inténtalo otra vez."
            )
        if error.code == "invalid_readiness_response":
            if connecting:
                return self.env._("%(message)s. Escríbenos para revisarlo.", message=error.message)
            return error_text(error, self.env)
        if error.code == CONNECTION_HOLD_CODE:
            return error.message
        message = self.env._(
            "Timbro no pudo revisar tu clave de facturación (%(code)s). Inténtalo otra vez en unos minutos; "
            "si se repite, escríbenos.",
            code=error.code,
        )
        if error.request_id:
            message = self.env._(
                "%(message)s Referencia para soporte: %(request_id)s.", message=message, request_id=error.request_id
            )
        return message

    def _timbro_disconnect(self):
        self.ensure_one()
        self._timbro_assert_administrator()
        self.env["l10n_do_timbro.billing_key"].sudo().search([("company_id", "=", self.id)]).unlink()
        self.sudo().with_context(**{CONNECTION_INTERNAL: True}).write(
            {
                "timbro_source_connection_id": False,
                "timbro_environment": False,
                "timbro_database_uuid": False,
                "timbro_connection_state": "not_connected",
            }
        )
        return True

    def _timbro_apply_readiness(self, projection):
        self.ensure_one()
        checked_at = fields.Datetime.now()
        Readiness = (
            self.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(l10n_do_timbro_readiness_internal=True)
        )
        existing = {row.document_type: row for row in Readiness.search([("company_id", "=", self.id)])}
        for values in projection["rows"]:
            complete_values = {
                "company_id": self.id,
                "document_type": values["document_type"],
                "status": values["status"],
                "unavailable_reason": values.get("unavailable_reason") or False,
                "authorization_id": values.get("authorization_id") or False,
                "authorization_state": values.get("authorization_state") or False,
                "starts_at": values.get("starts_at") or False,
                "ends_at": values.get("ends_at") or False,
                "next_available_sequence": values.get("next_available_sequence") or False,
                "remaining_capacity": values.get("remaining_capacity") or False,
                "expires_on": values.get("expires_on") or False,
                "effective_on": values["effective_on"],
                "checked_at": checked_at,
            }
            row = existing.pop(values["document_type"], None)
            if row:
                row.write(complete_values)
            else:
                Readiness.create(complete_values)
        if existing:
            Readiness.browse([row.id for row in existing.values()]).unlink()

        custody_status = projection["custody_status"]
        ready_codes = [row["document_type"] for row in projection["rows"] if row["status"] == "ready"]
        if projection["issuer_tax_id"] != self._timbro_company_tax_id():
            fiscal_state = "action_required"
            message = self._timbro_issuer_mismatch_message(projection["issuer_tax_id"])
        elif custody_status == "ready" and self.timbro_numbering_mode == "external":
            fiscal_state = "ready"
            message = self.env._("Puedes emitir con tu propia numeración; revisamos el rango en cada factura")
        elif custody_status == "ready" and ready_codes:
            fiscal_state = "ready"
            message = self.env._(
                "Puedes emitir: %(documents)s",
                documents=", ".join(f"{DOCUMENT_TYPE_NAMES[code]} (E{code})" for code in ready_codes),
            )
        elif custody_status == "ready":
            fiscal_state = "action_required"
            message = self.env._("Falta el rango de numeración de la DGII")
        elif custody_status == "unavailable":
            fiscal_state = "action_required"
            message = self.env._("Timbro no puede usar tu certificado de firma")
        else:
            fiscal_state = "not_ready"
            message = self.env._("Falta tu certificado de firma")
        self.sudo().with_context(**{CONNECTION_INTERNAL: True}).write(
            {
                "timbro_legal_issuer_id": projection["legal_issuer_id"],
                "timbro_issuer_tax_id": projection["issuer_tax_id"],
                "timbro_custody_readiness_state": custody_status,
                "timbro_fiscal_readiness_state": fiscal_state,
                "timbro_readiness_message": message,
                "timbro_last_checked_at": checked_at,
            }
        )
        self.env["l10n_do_timbro.outbox"].sudo()._rearm_held(self)

    def _timbro_refresh_readiness(self, *, raise_on_error=False):
        self.ensure_one()
        try:
            client = self._timbro_readiness_client()
            projection = normalize_readiness(
                client.numbering_readiness(),
                client.certificate_custody_readiness(),
                source_connection_id=self.timbro_source_connection_id,
                environment=self.timbro_environment,
            )
        except TimbroError as error:
            if isinstance(error, AuthenticationError):
                self._timbro_mark_key_rejected()
            if raise_on_error:
                raise UserError(self._timbro_call_error_message(error)) from error
            _logger.info("Timbro readiness refresh skipped for company %s: %s", self.id, error.code)
            return False
        self._timbro_apply_readiness(projection)
        return True

    def action_timbro_refresh_readiness(self):
        self.ensure_one()
        self._timbro_assert_administrator()
        self._timbro_refresh_readiness(raise_on_error=True)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Estado revisado"),
                "message": self.timbro_readiness_message,
                "type": "success" if self.timbro_fiscal_readiness_state == "ready" else "warning",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    @api.model
    def _cron_timbro_refresh_readiness(self):
        companies = self.sudo().search([("timbro_connection_state", "=", "connected")], limit=50)
        for company in companies:
            with self.env.cr.savepoint():
                company._timbro_refresh_readiness()

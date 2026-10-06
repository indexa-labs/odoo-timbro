# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging
import re
import secrets
from contextlib import suppress

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from timbro_invoices import APIConnectionError, AuthenticationError, PermissionDeniedError, ServerError, TimbroError

from .client import TimbroClient, TimbroRefusal, api_key_mode

CONFLICTING_EINVOICE_MODULES = ("l10n_do_edi", "l10n_do_ecf_invoicing", "l10n_do_accounting")
TIMBRO_WORKSPACE_URL = "https://app.timbro.do"
CONNECTION_HOLD_CODE = "connection_not_ready"
MODES = [("test", "Pruebas"), ("live", "En vivo")]
# Checkout's state for one capability in the key's mode.
CAPABILITY_STATUSES = [
    ("active", "Activo"),
    ("pending", "En revisión"),
    ("inactive", "Inactivo"),
    ("unavailable", "No disponible"),
]
SETUP_STATES = [
    ("unsupported", "No disponible"),
    ("conflict", "Otro módulo instalado"),
    ("rnc_missing", "Falta el RNC"),
    ("not_connected", "Sin conectar"),
    ("database_copy", "Copia de la base de datos"),
    ("key_rejected", "Clave rechazada"),
    ("action_required", "Requiere atención"),
    ("ready", "Listo"),
]
CONNECTION_INTERNAL = "l10n_do_timbro_connection_internal"
CONNECTION_FIELDS = frozenset(
    {
        "timbro_api_key",
        "timbro_mode",
        "timbro_database_uuid",
        "timbro_connection_state",
        "timbro_invoices_status",
        "timbro_payments_status",
        "timbro_status_message",
        "timbro_last_checked_at",
        "timbro_webhook_endpoint_id",
        "timbro_webhook_secret",
        "timbro_webhook_token",
    }
)
_logger = logging.getLogger(__name__)


def _digits(value):
    return re.sub(r"\D", "", value or "")


class ResCompany(models.Model):
    _inherit = "res.company"

    timbro_api_key = fields.Char(string="Clave de API", groups="base.group_system", copy=False)
    timbro_mode = fields.Selection(MODES, string="Modo", readonly=True, copy=False)
    timbro_database_uuid = fields.Char(string="Base de datos conectada", readonly=True, copy=False)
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
    timbro_invoices_status = fields.Selection(
        CAPABILITY_STATUSES, string="Facturas electrónicas", readonly=True, copy=False
    )
    timbro_payments_status = fields.Selection(CAPABILITY_STATUSES, string="Pagos", readonly=True, copy=False)
    timbro_status_message = fields.Text(string="Pendiente en Timbro", readonly=True, copy=False)
    timbro_last_checked_at = fields.Datetime(string="Última revisión", readonly=True, copy=False)
    timbro_webhook_endpoint_id = fields.Char(string="Webhook de Timbro", readonly=True, copy=False)
    timbro_webhook_secret = fields.Char(groups="base.group_system", copy=False)
    timbro_webhook_token = fields.Char(groups="base.group_system", copy=False, index="btree_not_null")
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
        "timbro_mode",
        "timbro_invoices_status",
        "timbro_status_message",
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
        if self._timbro_can_issue():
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
                self.env._("Pega tu clave de API de Timbro"),
                self.env._(
                    "Créala en Timbro (%(url)s), en Claves para desarrolladores, con acceso a Facturas y Pagos. "
                    "Una clave sk_test_ factura en pruebas y una sk_live_, en vivo.",
                    url=TIMBRO_WORKSPACE_URL,
                ),
            )
        if state == "database_copy":
            return (
                self.env._("Esta base de datos es una copia"),
                self.env._(
                    "Esta copia no envía facturas a Timbro. Para usarla, pega aquí una clave de API. "
                    "Usa una clave distinta de la base de datos original para poder revocarlas por separado."
                ),
            )
        if state == "key_rejected":
            return (
                self.env._("Timbro no acepta tu clave de API"),
                self.env._("Crea una clave nueva en Timbro, en Claves para desarrolladores, y pégala aquí."),
            )
        if state == "ready":
            if self.timbro_mode == "live":
                return (
                    self.env._("Listo para facturar en vivo"),
                    self.env._("Tus facturas electrónicas van a la DGII y tienen valor fiscal."),
                )
            return (
                self.env._("Listo para facturar en pruebas"),
                self.env._(
                    "Tus facturas van al ambiente de pruebas de la DGII (TesteCF) y no tienen valor fiscal. "
                    "Para facturar en vivo, pega una clave sk_live_."
                ),
            )
        return (
            self.timbro_status_message or self.env._("Termina la configuración en Timbro"),
            self.env._("Termínala en Timbro y luego pulsa «Revisar ahora»."),
        )

    def _timbro_can_issue(self):
        self.ensure_one()
        return self.timbro_invoices_status == "active"

    def _timbro_company_tax_id(self):
        self.ensure_one()
        return _digits(self.vat)

    def _timbro_current_database_uuid(self):
        return self.env["ir.config_parameter"].sudo().get_str("database.uuid")

    def _timbro_is_database_copy(self):
        self.ensure_one()
        return (
            self.timbro_connection_state != "not_connected"
            and self.timbro_database_uuid != self._timbro_current_database_uuid()
        )

    def _timbro_connection_blocker(self):
        """Return why this company cannot call Timbro now, or False."""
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
                "Timbro no acepta tu clave de API. Pega una nueva en Facturación › Configuración › Ajustes."
            )
        return False

    def _timbro_api_key(self):
        self.ensure_one()
        return self.sudo().timbro_api_key

    def _timbro_source_namespace(self):
        """The connection facts a fiscal submission keeps, so it is never sent through another mode."""
        self.ensure_one()
        return {"mode": self.timbro_mode}

    def _timbro_client(self):
        self.ensure_one()
        blocker = self._timbro_connection_blocker()
        key = self._timbro_api_key()
        if blocker or not key:
            raise self._timbro_connection_hold(blocker or self.env._("Falta la clave de API"))
        return TimbroClient(key)

    def _timbro_connection_hold(self, reason):
        return TimbroRefusal(
            CONNECTION_HOLD_CODE,
            reason,
            retryable=True,
            action=self.env._("Odoo la envía cuando la conexión con Timbro vuelva a estar lista."),
        )

    def _timbro_internal_write(self, values):
        self.sudo().with_context(**{CONNECTION_INTERNAL: True}).write(values)

    def _timbro_mark_key_rejected(self):
        self.ensure_one()
        self._timbro_internal_write(
            {"timbro_connection_state": "key_rejected", "timbro_last_checked_at": fields.Datetime.now()}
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

    def _timbro_assert_administrator(self):
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(self.env._("Solo un administrador de Odoo puede cambiar la conexión con Timbro."))

    def write(self, values):
        if CONNECTION_FIELDS.intersection(values) and not self.env.context.get(CONNECTION_INTERNAL):
            raise UserError(
                self.env._("La conexión con Timbro solo se cambia desde Facturación › Configuración › Ajustes.")
            )
        if "vat" in values and any(
            company.timbro_connection_state != "not_connected"
            and _digits(values["vat"]) != company._timbro_company_tax_id()
            for company in self
        ):
            raise UserError(self.env._("Desconecta Timbro antes de cambiar el RNC; la clave de API es de este RNC."))
        return super().write(values)

    def _timbro_connect(self, key):
        """Connect this company with a pasted Timbro API key."""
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
        mode = api_key_mode(key)
        if not mode:
            raise UserError(
                self.env._(
                    "Esa no es una clave de API completa de Timbro. Cópiala otra vez completa; "
                    "empieza con sk_test_ o sk_live_."
                )
            )
        try:
            business = TimbroClient(key).business.retrieve()
        except TimbroError as error:
            raise UserError(self._timbro_call_error_message(error)) from error
        if _digits(business.get("rnc")) != self._timbro_company_tax_id():
            raise UserError(
                self.env._(
                    "La clave es del negocio con RNC %(business)s y tu compañía tiene el RNC %(company)s. "
                    "Corrige el RNC o pega una clave del negocio con RNC %(company)s.",
                    business=_digits(business.get("rnc")),
                    company=self._timbro_company_tax_id(),
                )
            )
        if self._timbro_is_database_copy():
            # The endpoint belongs to the original database; this copy registers its own.
            self._timbro_internal_write(
                {"timbro_webhook_endpoint_id": False, "timbro_webhook_secret": False, "timbro_webhook_token": False}
            )
        self._timbro_internal_write(
            {
                "timbro_api_key": key,
                "timbro_mode": mode,
                "timbro_database_uuid": self._timbro_current_database_uuid(),
                "timbro_connection_state": "connected",
            }
        )
        self._timbro_apply_business(business)
        self._timbro_register_webhook()
        self._timbro_release_held_work()
        return True

    def _timbro_webhook_events(self):
        """The events this database handles; Timbro sends each one to the company's endpoint."""
        return ["invoice.accepted", "invoice.rejected", "invoice.operatorRequired", "invoice.ready"]

    def _timbro_register_webhook(self):
        """Replace this company's webhook endpoint; without one, Odoo keeps polling."""
        self.ensure_one()
        client = self._timbro_client()
        self._timbro_delete_webhook(client)
        token = secrets.token_urlsafe(32)
        url = f"{self.get_base_url()}/timbro/webhook/{token}"
        if not url.startswith("https://"):
            # Timbro delivers only to HTTPS, so a local or intranet server relies on polling.
            return
        try:
            endpoint = client.webhook_endpoints.create(
                {"url": url, "enabledEvents": self._timbro_webhook_events()},
                idempotency_key=f"odoo:{self._timbro_current_database_uuid()}:{self.id}:webhook:{token}",
            )
        except TimbroError as error:
            _logger.warning("Timbro webhook registration failed for company %s: %s", self.id, error)
            return
        self._timbro_internal_write(
            {
                "timbro_webhook_endpoint_id": endpoint["id"],
                "timbro_webhook_secret": endpoint["secret"],
                "timbro_webhook_token": token,
            }
        )

    def _timbro_delete_webhook(self, client):
        self.ensure_one()
        if self.timbro_webhook_endpoint_id:
            try:
                client.webhook_endpoints.delete(self.timbro_webhook_endpoint_id)
            except TimbroError as error:
                _logger.info("Timbro webhook endpoint %s not deleted: %s", self.timbro_webhook_endpoint_id, error.code)
        self._timbro_internal_write(
            {"timbro_webhook_endpoint_id": False, "timbro_webhook_secret": False, "timbro_webhook_token": False}
        )

    def _timbro_handle_webhook_event(self, event):
        """Act on a verified event; events are thin, so each handler refetches what it names."""
        self.ensure_one()
        if event["type"].startswith("invoice."):
            rows = self.env["l10n_do_timbro.outbox"].search(
                [("company_id", "=", self.id), ("timbro_invoice_id", "=", event["data"]["id"])]
            )
            for row in rows:
                # A row locked by the outbox cron is being checked already.
                with suppress(UserError):
                    row._request_reconciliation()

    def _timbro_call_error_message(self, error):
        if not isinstance(error, TimbroRefusal):
            _logger.warning("Timbro business call failed for company %s: %s", self.id, error)
        if isinstance(error, AuthenticationError):
            return self.env._(
                "Timbro no acepta esta clave de API. Revisa que la copiaste completa o crea una nueva en Timbro."
            )
        if isinstance(error, PermissionDeniedError):
            return self.env._("Esta clave de API no puede leer tu negocio. Crea una con acceso a Facturas y Pagos.")
        if isinstance(error, (APIConnectionError, ServerError)):
            return self.env._(
                "No pudimos comunicarnos con Timbro. Revisa la conexión a Internet de Odoo e inténtalo otra vez."
            )
        if error.code == CONNECTION_HOLD_CODE:
            return error.message
        message = self.env._(
            "Timbro no pudo revisar tu clave de API (%(code)s). Inténtalo otra vez en unos minutos; "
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
        if self.timbro_webhook_endpoint_id and not self._timbro_connection_blocker():
            self._timbro_delete_webhook(self._timbro_client())
        self._timbro_internal_write(
            dict.fromkeys(CONNECTION_FIELDS, False) | {"timbro_connection_state": "not_connected"}
        )
        return True

    def _timbro_apply_business(self, business):
        """Store what Checkout reports for this company's mode: each capability and what remains to activate it."""
        self.ensure_one()
        capabilities = business["capabilities"]
        statuses = {name: capabilities[name][self.timbro_mode]["status"] for name in ("invoices", "payments")}
        pending = [
            requirement
            for requirement in business["requirements"]
            if "invoices" in requirement["blocks"] and requirement.get("mode", self.timbro_mode) == self.timbro_mode
        ]
        message = False
        if statuses["invoices"] != "active":
            if any(requirement["owner"] == "merchant" for requirement in pending):
                message = self.env._("Te falta completar la configuración del negocio en Timbro")
            elif pending:
                message = self.env._("Timbro o la DGII están revisando tu configuración")
            else:
                message = self.env._("Las facturas electrónicas todavía no están activas en Timbro")
        self._timbro_internal_write(
            {
                "timbro_invoices_status": statuses["invoices"],
                "timbro_payments_status": statuses["payments"],
                "timbro_status_message": message,
                "timbro_last_checked_at": fields.Datetime.now(),
            }
        )

    def _timbro_refresh_readiness(self, *, raise_on_error=False):
        self.ensure_one()
        try:
            business = self._timbro_client().business.retrieve()
        except TimbroError as error:
            if isinstance(error, AuthenticationError):
                self._timbro_mark_key_rejected()
            if raise_on_error:
                raise UserError(self._timbro_call_error_message(error)) from error
            _logger.info("Timbro readiness refresh skipped for company %s: %s", self.id, error.code)
            return False
        self._timbro_apply_business(business)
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
                "message": self.timbro_setup_heading,
                "type": "success" if self._timbro_can_issue() else "warning",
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

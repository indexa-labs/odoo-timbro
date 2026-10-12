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
from .setup_progress import setup_progress

CONFLICTING_EINVOICE_MODULES = ("l10n_do_edi", "l10n_do_ecf_invoicing", "l10n_do_accounting")
TIMBRO_WORKSPACE_URL = "https://app.timbro.do"
CONNECTION_HOLD_CODE = "connection_not_ready"
MODES = [("test", "Test"), ("live", "Live")]
# Checkout's state for one capability in the key's mode.
CAPABILITY_STATUSES = [
    ("active", "Active"),
    ("pending", "Under review"),
    ("inactive", "Inactive"),
    ("unavailable", "Unavailable"),
]
SETUP_STATES = [
    ("unsupported", "Unavailable"),
    ("conflict", "Another module installed"),
    ("rnc_missing", "RNC missing"),
    ("not_connected", "Not connected"),
    ("database_copy", "Database copy"),
    ("key_rejected", "Key rejected"),
    ("action_required", "Action required"),
    ("ready", "Ready"),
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
        "timbro_unready_document_codes",
        "timbro_status_message",
        "timbro_last_checked_at",
        "timbro_webhook_endpoint_id",
        "timbro_webhook_secret",
        "timbro_webhook_token",
        "timbro_setup_progress",
        "timbro_test_invoice",
    }
)
_logger = logging.getLogger(__name__)


def _digits(value):
    return re.sub(r"\D", "", value or "")


class ResCompany(models.Model):
    _inherit = "res.company"

    timbro_api_key = fields.Char(string="API key", groups="base.group_system", copy=False)
    timbro_mode = fields.Selection(MODES, string="Mode", readonly=True, copy=False)
    timbro_database_uuid = fields.Char(string="Connected database", readonly=True, copy=False)
    timbro_connection_state = fields.Selection(
        [
            ("not_connected", "Not connected"),
            ("connected", "Connected"),
            ("key_rejected", "Key rejected"),
        ],
        string="Timbro connection",
        default="not_connected",
        required=True,
        readonly=True,
        copy=False,
    )
    timbro_invoices_status = fields.Selection(
        CAPABILITY_STATUSES, string="Electronic invoices", readonly=True, copy=False
    )
    timbro_payments_status = fields.Selection(CAPABILITY_STATUSES, string="Payments", readonly=True, copy=False)
    timbro_unready_document_codes = fields.Char(
        string="Document types not ready",
        readonly=True,
        copy=False,
        help="e-CF types Timbro cannot issue yet in this mode, such as 34,45; empty when every type is ready.",
    )
    timbro_ecf_sender = fields.Selection(
        [("timbro", "Timbro"), ("odoo", "Odoo")],
        string="e-CF sender",
        default="timbro",
        required=True,
        help="Who emails the e-CF to the customer. Only one of them sends it.",
    )
    timbro_status_message = fields.Text(string="Pending in Timbro", readonly=True, copy=False)
    timbro_last_checked_at = fields.Datetime(string="Last check", readonly=True, copy=False)
    timbro_webhook_endpoint_id = fields.Char(string="Timbro webhook", readonly=True, copy=False)
    timbro_webhook_secret = fields.Char(groups="base.group_system", copy=False)
    timbro_webhook_token = fields.Char(groups="base.group_system", copy=False, index="btree_not_null")
    timbro_conflict_message = fields.Char(compute="_compute_timbro_conflict_message")
    timbro_setup_state = fields.Selection(
        SETUP_STATES, string="Electronic invoicing status", compute="_compute_timbro_setup"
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
            "Another electronic invoicing module is installed (%(module)s). Uninstall it before connecting "
            "Timbro so that no invoice is sent twice.",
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
                    "Timbro only invoices for businesses in the Dominican Republic that invoice in Dominican pesos"
                ),
                self.env._(
                    "To use Timbro, your company's fiscal country must be the Dominican Republic and its "
                    "currency the Dominican peso (DOP)."
                ),
            )
        if state == "conflict":
            return self.env._("Another electronic invoicing module is installed"), self.timbro_conflict_message
        if state == "rnc_missing":
            return (
                self.env._("Add your company's RNC"),
                self.env._(
                    "Enter it in your company's details, where Odoo fills in the legal name from the DGII "
                    "taxpayer directory."
                ),
            )
        if state == "not_connected":
            return (
                self.env._("Paste your Timbro API key"),
                self.env._(
                    "Create it in Timbro (%(url)s), under Developer keys, with access to Invoices and Payments. "
                    "An sk_test_ key invoices in test mode and an sk_live_ key in live mode.",
                    url=TIMBRO_WORKSPACE_URL,
                ),
            )
        if state == "database_copy":
            return (
                self.env._("This database is a copy"),
                self.env._(
                    "This copy does not send invoices to Timbro. To use it, paste an API key here. Use a key "
                    "different from the original database's so you can revoke them separately."
                ),
            )
        if state == "key_rejected":
            return (
                self.env._("Timbro does not accept your API key"),
                self.env._("Create a new key in Timbro, under Developer keys, and paste it here."),
            )
        if state == "ready":
            if self.timbro_mode == "live":
                return (
                    self.env._("Ready to invoice in live mode"),
                    self.env._("Your electronic invoices go to the DGII and have fiscal value."),
                )
            return (
                self.env._("Ready to invoice in test mode"),
                self.env._(
                    "Your invoices go to the DGII test environment (TesteCF) and have no fiscal value. To "
                    "invoice in live mode, paste an sk_live_ key."
                ),
            )
        return (
            self.timbro_status_message or self.env._("Finish the setup in Timbro"),
            self.env._("Finish it in Timbro, then click “Check now”."),
        )

    def _timbro_can_issue(self, document_code=None):
        """Whether Timbro issues electronic invoices for this company, and the given e-CF type if one is named."""
        self.ensure_one()
        unready = (self.timbro_unready_document_codes or "").split(",")
        return self.timbro_invoices_status == "active" and document_code not in unready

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
            return self.env._("Connect Odoo to Timbro in Invoicing › Configuration › Settings.")
        if self._timbro_is_database_copy():
            return self.env._(
                "This database is a copy and does not send invoices. Connect it in Invoicing › Configuration › "
                "Settings."
            )
        if self.timbro_connection_state == "key_rejected":
            return self.env._(
                "Timbro does not accept your API key. Paste a new one in Invoicing › Configuration › Settings."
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
            raise self._timbro_connection_hold(blocker or self.env._("The API key is missing"))
        return TimbroClient(key)

    def _timbro_connection_hold(self, reason):
        return TimbroRefusal(
            CONNECTION_HOLD_CODE,
            reason,
            retryable=True,
            action=self.env._("Odoo sends it when the Timbro connection is ready again."),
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
            raise AccessError(self.env._("Only an Odoo administrator can change the Timbro connection."))

    def write(self, values):
        if CONNECTION_FIELDS.intersection(values) and not self.env.context.get(CONNECTION_INTERNAL):
            raise UserError(
                self.env._("The Timbro connection can only be changed from Invoicing › Configuration › Settings.")
            )
        if "vat" in values and any(
            company.timbro_connection_state != "not_connected"
            and _digits(values["vat"]) != company._timbro_company_tax_id()
            for company in self
        ):
            raise UserError(self.env._("Disconnect Timbro before changing the RNC. The API key belongs to this RNC."))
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
            raise UserError(self.env._("Enter your company's RNC before connecting Timbro."))
        key = (key or "").strip()
        mode = api_key_mode(key)
        if not mode:
            raise UserError(
                self.env._(
                    "That is not a complete Timbro API key. Copy it again in full; it starts with sk_test_ or sk_live_."
                )
            )
        try:
            business = TimbroClient(key).business.retrieve()
        except TimbroError as error:
            raise UserError(self._timbro_call_error_message(error)) from error
        if _digits(business.get("rnc")) != self._timbro_company_tax_id():
            raise UserError(
                self.env._(
                    "The key belongs to the business with RNC %(business)s, and your company has the RNC "
                    "%(company)s. Correct the RNC or paste a key for the business with RNC %(company)s.",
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
        return [
            "invoice.accepted",
            "invoice.rejected",
            "invoice.operatorRequired",
            "invoice.ready",
            "invoice.deliverySent",
            "invoice.deliveryFailed",
        ]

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
        if event["type"] in {"invoice.deliverySent", "invoice.deliveryFailed"}:
            rows = self.env["l10n_do_timbro.outbox"].search(
                [("company_id", "=", self.id), ("timbro_invoice_id", "=", event["data"]["id"])]
            )
            for row in rows:
                row._origin_record()._timbro_refresh_delivery(event["data"]["deliveryId"])
        elif event["type"].startswith("invoice."):
            rows = self.env["l10n_do_timbro.outbox"].search(
                [("company_id", "=", self.id), ("timbro_invoice_id", "=", event["data"]["id"])]
            )
            for row in rows:
                # A row locked by the outbox cron is being checked already.
                with suppress(UserError):
                    row._request_reconciliation()
            self._timbro_refresh_after_event(event)

    def _timbro_call_error_message(self, error):
        if not isinstance(error, TimbroRefusal):
            _logger.warning("Timbro business call failed for company %s: %s", self.id, error)
        if isinstance(error, AuthenticationError):
            return self.env._(
                "Timbro does not accept this API key. Check that you copied all of it, or create a new one in Timbro."
            )
        if isinstance(error, PermissionDeniedError):
            return self.env._(
                "This API key cannot read your business. Create one with access to Invoices and Payments."
            )
        if isinstance(error, (APIConnectionError, ServerError)):
            return self.env._("We could not reach Timbro. Check Odoo's Internet connection and try again.")
        if error.code == CONNECTION_HOLD_CODE:
            return error.message
        message = self.env._(
            "Timbro could not check your API key (%(code)s). Try again in a few minutes; if it keeps happening, "
            "contact us.",
            code=error.code,
        )
        if error.request_id:
            message = self.env._(
                "%(message)s Support reference: %(request_id)s.", message=message, request_id=error.request_id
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
        # Each e-CF type's numbering and certificate readiness; Timbro omits it when it cannot tell.
        document_types = ((business.get("invoicing") or {}).get(self.timbro_mode) or {}).get("documentTypes") or []
        unready = sorted(entry["type"].removeprefix("E") for entry in document_types if entry["status"] != "ready")
        message = False
        if statuses["invoices"] != "active":
            if any(requirement["owner"] == "merchant" for requirement in pending):
                message = self.env._("You still need to finish your company setup in Timbro")
            elif pending:
                message = self.env._("Timbro or the DGII are reviewing your setup")
            else:
                message = self.env._("Electronic invoices are not active in Timbro yet")
        self._timbro_internal_write(
            {
                "timbro_invoices_status": statuses["invoices"],
                "timbro_payments_status": statuses["payments"],
                "timbro_unready_document_codes": ",".join(unready) or False,
                "timbro_status_message": message,
                "timbro_setup_progress": setup_progress(business, self.timbro_mode),
                "timbro_last_checked_at": fields.Datetime.now(),
            }
        )

    def _timbro_refresh_readiness(self, *, raise_on_error=False):
        self.ensure_one()
        try:
            client = self._timbro_client()
            business = client.business.retrieve()
        except TimbroError as error:
            if isinstance(error, AuthenticationError):
                self._timbro_mark_key_rejected()
            if raise_on_error:
                raise UserError(self._timbro_call_error_message(error)) from error
            _logger.info("Timbro readiness refresh skipped for company %s: %s", self.id, error.code)
            return False
        self._timbro_apply_business(business)
        try:
            self._timbro_refresh_test_invoice(client)
        except TimbroError as error:
            _logger.info("Timbro test invoice refresh skipped for company %s: %s", self.id, error.code)
        return True

    def action_timbro_refresh_readiness(self):
        self.ensure_one()
        self._timbro_assert_administrator()
        self._timbro_refresh_readiness(raise_on_error=True)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Status checked"),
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

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging
import secrets
from datetime import datetime
from zoneinfo import ZoneInfo

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from timbro_sdk import (
    APIConnectionError,
    AuthenticationError,
    IntegrationCredential,
    PermissionDeniedError,
    ServerError,
    TimbroError,
)

from .client import TimbroRefusal

TIMBRO_WORKSPACE_URL = "https://app.timbro.do"
# Where an owner or administrator of the business approves live mode for an integration.
TIMBRO_INTEGRATIONS_PATH = "/settings/business?tab=connections"
CONNECTION_HOLD_CODE = "connection_not_ready"
MODES = [("test", "Test"), ("live", "Live")]
# Checkout's state for one capability in the integration's mode.
CAPABILITY_STATUSES = [
    ("active", "Active"),
    ("pending", "Under review"),
    ("inactive", "Inactive"),
    ("unavailable", "Unavailable"),
]
# The scope family that each webhook event's object belongs to; Timbro delivers only the families a token holds.
EVENT_FAMILIES = {
    "invoice": "invoices",
    "payment": "payments",
    "refund": "refunds",
    "subscription": "subscriptions",
}
# The foreign currencies Timbro publishes DGII's reference rate for.
RATE_CURRENCIES = ("USD", "EUR")
READINESS_CYCLE_PARAMETER = "timbro.readiness_cycle_started_at"
DOMINICAN_TIME = ZoneInfo("America/Santo_Domingo")
_logger = logging.getLogger(__name__)


class TimbroIntegration(models.Model):
    """One company's connection to its Timbro business, for every Timbro add-on.

    The company calls Timbro as its own machine client, registered when an administrator signs in to Timbro
    and approves the connection. The record exists while the company is connected. Only the methods below
    change it, as the system user, so nobody edits the private key or a webhook secret through the ORM.
    Every other add-on reaches the credential through `_credential`.
    """

    _name = "timbro.integration"
    _description = "Timbro integration"
    _rec_name = "company_id"

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="cascade", readonly=True)
    # The machine client registered at sign-in, and the RSA key whose public half Timbro holds.
    client_id = fields.Char(string="Integration client", required=True, readonly=True, copy=False)
    private_key = fields.Char(groups="base.group_system", copy=False)
    key_id = fields.Char(readonly=True, copy=False)
    mode = fields.Selection(MODES, readonly=True, required=True, copy=False)
    database_uuid = fields.Char(string="Connected database", readonly=True, copy=False)
    state = fields.Selection(
        [("connected", "Connected"), ("revoked", "Approval revoked")],
        default="connected",
        required=True,
        readonly=True,
        copy=False,
    )
    is_database_copy = fields.Boolean(compute="_compute_is_database_copy")
    invoices_status = fields.Selection(CAPABILITY_STATUSES, string="Electronic invoices", readonly=True, copy=False)
    payments_status = fields.Selection(CAPABILITY_STATUSES, string="Payments", readonly=True, copy=False)
    last_checked_at = fields.Datetime(string="Last check", readonly=True, copy=False)
    # When the readiness cron last tried this integration, answered or not, so a failing one cannot hold the queue.
    readiness_attempted_at = fields.Datetime(readonly=True, copy=False)
    webhook_endpoint_id = fields.Char(string="Timbro webhook", readonly=True, copy=False)
    webhook_secret = fields.Char(groups="base.group_system", copy=False)
    webhook_token = fields.Char(groups="base.group_system", copy=False, index="btree_not_null")

    _company_uniq = models.Constraint("unique(company_id)", "A company has one Timbro integration.")

    @api.depends("database_uuid")
    def _compute_is_database_copy(self):
        current = self._current_database_uuid()
        for integration in self:
            integration.is_database_copy = integration.database_uuid != current

    @api.model
    def _current_database_uuid(self):
        return self.env["ir.config_parameter"].sudo().get_str("database.uuid")

    def _credential(self):
        """What authenticates this company's calls to Timbro; nothing else reads the private key."""
        integration = self.sudo()
        return IntegrationCredential(
            client_id=integration.client_id,
            private_key=integration.private_key,
            key_id=integration.key_id,
            mode=integration.mode,
        )

    def _blocker(self):
        """Return why this integration cannot call Timbro now, or False."""
        self.ensure_one()
        if self.is_database_copy:
            return self.env._(
                "This database is a copy and does not send invoices or take payments. Connect it in Invoicing › "
                "Configuration › Settings."
            )
        if self.state == "revoked":
            return self.env._(
                "Timbro no longer accepts this integration. Connect again in Invoicing › Configuration › Settings."
            )
        return False

    def _hold(self, reason):
        return TimbroRefusal(
            CONNECTION_HOLD_CODE,
            reason,
            retryable=True,
            action=self.env._("Odoo sends it when the Timbro connection is ready again."),
        )

    def _mark_revoked(self):
        """Timbro refused the integration's key: its approval was revoked or expired, so the company reconnects."""
        self.ensure_one()
        self.sudo().write({"state": "revoked", "last_checked_at": fields.Datetime.now()})

    def _assert_administrator(self):
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(self.env._("Only an Odoo administrator can change the Timbro connection."))

    def _call_error_message(self, error):
        """The sentence for a failed business call."""
        if not isinstance(error, TimbroRefusal):
            _logger.warning("Timbro business call failed for company %s: %s", self.company_id.id, error)
        if isinstance(error, AuthenticationError):
            return self.env._("Timbro no longer accepts this integration. Connect again.")
        if isinstance(error, PermissionDeniedError):
            return self.env._("Timbro did not let this integration read your business.")
        if isinstance(error, (APIConnectionError, ServerError)):
            return self.env._("We could not reach Timbro. Check Odoo's Internet connection and try again.")
        if error.code == CONNECTION_HOLD_CODE:
            return error.message
        message = self.env._(
            "Timbro could not read your business (%(code)s). Try again in a few minutes; if it keeps happening, "
            "contact us.",
            code=error.code,
        )
        if error.request_id:
            message = self.env._(
                "%(message)s Support reference: %(request_id)s.", message=message, request_id=error.request_id
            )
        return message

    def _granted_families(self):
        """The scope families Timbro granted this integration in its mode, such as {"invoices", "payments"}."""
        self.ensure_one()
        return self.company_id._timbro_client().granted_families()

    def _register_webhook(self):
        """Replace this company's webhook endpoint; without one, Odoo keeps polling."""
        self.ensure_one()
        company = self.company_id
        client = company._timbro_client()
        self._delete_webhook(client)
        token = secrets.token_urlsafe(32)
        url = f"{company.get_base_url()}/timbro/webhook/{token}"
        if not url.startswith("https://"):
            # Timbro delivers only to HTTPS, so a local or intranet server relies on polling.
            return
        try:
            families = self._granted_families()
            # Timbro refuses an event of a family the integration was not granted.
            events = [
                event for event in company._timbro_webhook_events() if EVENT_FAMILIES[event.split(".")[0]] in families
            ]
            if not events:
                return
            endpoint = client.webhook_endpoints.create(
                {"url": url, "enabledEvents": events},
                idempotency_key=f"odoo:{self.database_uuid}:{company.id}:webhook:{token}",
            )
        except TimbroError as error:
            _logger.warning("Timbro webhook registration failed for company %s: %s", company.id, error)
            return
        self.sudo().write(
            {
                "webhook_endpoint_id": endpoint["id"],
                "webhook_secret": endpoint["secret"],
                "webhook_token": token,
            }
        )

    def _delete_webhook(self, client):
        self.ensure_one()
        if self.webhook_endpoint_id:
            try:
                client.webhook_endpoints.delete(self.webhook_endpoint_id)
            except TimbroError as error:
                _logger.info("Timbro webhook endpoint %s not deleted: %s", self.webhook_endpoint_id, error.code)
        self._forget_webhook()

    def _forget_webhook(self):
        self.sudo().write({"webhook_endpoint_id": False, "webhook_secret": False, "webhook_token": False})

    def _apply_business(self, business):
        """Store what Checkout reports for this integration's mode: each capability's status."""
        self.ensure_one()
        capabilities = business["capabilities"]
        self.sudo().write(
            {
                "invoices_status": capabilities["invoices"][self.mode]["status"],
                "payments_status": capabilities["payments"][self.mode]["status"],
                "last_checked_at": fields.Datetime.now(),
            }
        )

    def _refresh_readiness(self, *, raise_on_error=False):
        """Read the business again; return whether Timbro answered."""
        self.ensure_one()
        try:
            business = self.company_id._timbro_admin_client().business.retrieve()
        except TimbroError as error:
            if isinstance(error, AuthenticationError):
                self._mark_revoked()
            if raise_on_error:
                raise UserError(self._call_error_message(error)) from error
            _logger.info("Timbro readiness refresh skipped for company %s: %s", self.company_id.id, error.code)
            return False
        self._apply_business(business)
        return True

    def _disconnect(self):
        """Remove the integration: Timbro stops sending to this database and Odoo forgets the credential."""
        self.ensure_one()
        self._assert_administrator()
        if self.webhook_endpoint_id and not self._blocker():
            self._delete_webhook(self.company_id._timbro_client())
        self.sudo().unlink()

    def _import_exchange_rates(self):
        """Record the DGII reference rate Timbro applies to today's invoices, for each active foreign currency.

        Timbro answers with its latest observation before today and dates it with `rateDate`. Odoo 20 applies a rate
        from the day after its date, so storing it under `rateDate` gives today's invoices the rate Timbro applies. A
        rate the company already has for that date, entered by hand or imported earlier, is kept.
        """
        self.ensure_one()
        company = self.company_id.root_id
        currencies = self.env["res.currency"].search([("name", "in", RATE_CURRENCIES)])
        if company.currency_id.name != "DOP" or not currencies or self._blocker():
            return
        today = datetime.now(DOMINICAN_TIME).date()
        rates = self.env["res.currency.rate"].sudo()
        for currency in currencies:
            try:
                client = self.company_id._timbro_client()
                observation = client.exchange_rates.retrieve(currency.name, date=today.isoformat())
            except TimbroError as error:
                _logger.info("Timbro has no %s rate for %s: %s", currency.name, today, error.code)
                continue
            rate_date = fields.Date.to_date(observation["rateDate"])
            if rates.search_count(
                [("currency_id", "=", currency.id), ("company_id", "=", company.id), ("name", "=", rate_date)], limit=1
            ):
                continue
            rates.create(
                {
                    "currency_id": currency.id,
                    "company_id": company.id,
                    "name": rate_date,
                    "inverse_company_rate": float(observation["rate"]),
                }
            )

    @api.model
    def _cron_refresh_readiness(self):
        """Read each connected business once per cycle of the cron, least recently tried first.

        A database can hold many businesses, so the run reports its progress and the cron resumes where its time
        ran out. A cycle reads every business not tried since the cycle started; once none is left, the next run
        starts a new cycle. Odoo's `lastcall` cannot mark a cycle: it is when the last run started, so it falls
        before the businesses that run tried.
        """
        Parameters = self.env["ir.config_parameter"].sudo()

        def due(started):
            return self.sudo().search(
                [
                    ("state", "=", "connected"),
                    "|",
                    ("readiness_attempted_at", "=", False),
                    ("readiness_attempted_at", "<", started),
                ],
                order="readiness_attempted_at ASC NULLS FIRST, id",
            )

        started = Parameters.get_str(READINESS_CYCLE_PARAMETER)
        integrations = due(started) if started else self.browse()
        if not integrations:
            started = fields.Datetime.to_string(fields.Datetime.now())
            Parameters.set_str(READINESS_CYCLE_PARAMETER, started)
            integrations = due(started)
        Cron = self.env["ir.cron"]
        Cron._commit_progress(remaining=len(integrations))
        for integration in integrations:
            integration.readiness_attempted_at = fields.Datetime.now()
            with self.env.cr.savepoint():
                integration._refresh_readiness()
            if not Cron._commit_progress(1):
                break

    @api.model
    def _cron_import_exchange_rates(self):
        for integration in self.sudo().search([("state", "=", "connected")]):
            with self.env.cr.savepoint():
                integration._import_exchange_rates()

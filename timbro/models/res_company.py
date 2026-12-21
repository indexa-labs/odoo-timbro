# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import dataclasses
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain
from timbro_sdk import AuthenticationError, IntegrationCredential, TimbroError

from .client import TimbroAdminClient, TimbroClient
from .timbro_integration import TIMBRO_INTEGRATIONS_PATH, TIMBRO_WORKSPACE_URL

SETUP_STATES = [
    ("unsupported", "Unavailable"),
    ("not_connected", "Not connected"),
    ("database_copy", "Database copy"),
    ("revoked", "Approval revoked"),
    ("connected", "Connected"),
]


def _digits(value):
    return re.sub(r"\D", "", value or "")


class ResCompany(models.Model):
    _inherit = "res.company"

    timbro_integration_ids = fields.One2many("timbro.integration", "company_id", string="Timbro Integrations")
    timbro_integration_id = fields.Many2one(
        "timbro.integration", compute="_compute_timbro_integration_id", search="_search_timbro_integration_id"
    )
    timbro_connection_state = fields.Selection(
        [("not_connected", "Not connected"), ("connected", "Connected"), ("revoked", "Approval revoked")],
        string="Timbro connection",
        compute="_compute_timbro_connection_state",
    )
    timbro_setup_state = fields.Selection(SETUP_STATES, string="Timbro status", compute="_compute_timbro_setup")
    timbro_setup_heading = fields.Char(compute="_compute_timbro_setup")
    timbro_setup_help = fields.Text(compute="_compute_timbro_setup")

    @api.depends("timbro_integration_ids")
    def _compute_timbro_integration_id(self):
        for company in self:
            company.timbro_integration_id = company._timbro_integration()

    def _search_timbro_integration_id(self, operator, value):
        # Odoo searches this field to find what depends on an integration, and a company has at most one.
        return Domain("timbro_integration_ids", operator, value)

    @api.depends("timbro_integration_ids.state")
    def _compute_timbro_connection_state(self):
        for company in self:
            integration = company._timbro_integration()
            company.timbro_connection_state = integration.state if integration else "not_connected"

    @api.depends(
        "account_fiscal_country_id",
        "currency_id",
        "timbro_integration_ids.state",
        "timbro_integration_ids.mode",
        "timbro_integration_ids.database_uuid",
    )
    def _compute_timbro_setup(self):
        for company in self:
            state = company._timbro_setup_state_value()
            heading, help_text = company._timbro_setup_copy(state)
            company.timbro_setup_state = state
            company.timbro_setup_heading = heading
            company.timbro_setup_help = help_text

    def _timbro_integration(self):
        """The company's Timbro integration, or an empty record while it is not connected."""
        self.ensure_one()
        return self.sudo().timbro_integration_ids[:1]

    def _timbro_setup_state_value(self):
        self.ensure_one()
        if self.account_fiscal_country_id.code != "DO" or self.currency_id.name != "DOP":
            return "unsupported"
        integration = self._timbro_integration()
        if not integration:
            return "not_connected"
        if integration.is_database_copy:
            return "database_copy"
        return integration.state

    def _timbro_setup_copy(self, state):
        if state == "unsupported":
            return (
                self.env._("Timbro works only for companies in the Dominican Republic"),
                self.env._(
                    "Set the company's fiscal country to the Dominican Republic and its currency to the Dominican "
                    "peso (DOP)."
                ),
            )
        if state == "not_connected":
            return (
                self.env._("Connect Odoo to Timbro"),
                self.env._(
                    "Sign in to Timbro and connect the business with this company's RNC. "
                    "Odoo fills in what your company is missing "
                    "and starts in test mode."
                ),
            )
        if state == "database_copy":
            return (
                self.env._("This database is a copy"),
                self.env._("This copy does not talk to Timbro. To use it, connect it again."),
            )
        if state == "revoked":
            return (
                self.env._("Timbro no longer accepts this integration"),
                self.env._("Its approval was removed in Timbro or expired. Connect again."),
            )
        if self._timbro_integration().mode == "live":
            return (
                self.env._("Connected to Timbro in live mode"),
                self.env._("Invoices have fiscal value and cards are charged."),
            )
        return (
            self.env._("Connected to Timbro in test mode"),
            self.env._(
                "Nothing has fiscal value and no card is charged. To go live, approve live mode in Timbro, "
                "under Settings › Integrations, and switch here."
            ),
        )

    def _timbro_company_tax_id(self):
        self.ensure_one()
        return _digits(self.vat)

    def _timbro_portal_url(self, path=""):
        """The Portal Timbro address of `path` for this company's business.

        The link names the company's RNC, so Portal opens that business even when the person last used another.
        """
        self.ensure_one()
        parts = urlsplit(path)
        query = parse_qsl(parts.query)
        if rnc := self._timbro_company_tax_id():
            query.append(("rnc", rnc))
        return f"{TIMBRO_WORKSPACE_URL}{parts.path or '/'}{'?' + urlencode(query) if query else ''}"

    def _timbro_current_database_uuid(self):
        return self.env["timbro.integration"]._current_database_uuid()

    def _timbro_connection_blocker(self, application=None):
        """Return why this company cannot call Timbro now, or False; `application` names the add-on that calls it."""
        self.ensure_one()
        integration = self._timbro_integration()
        if not integration:
            return self.env._("Connect Odoo to Timbro in Invoicing › Configuration › Settings.")
        return integration._blocker()

    def _timbro_connection_hold(self, reason):
        return self._timbro_integration()._hold(reason)

    def _timbro_client(self, application=None, *, max_retries=None):
        """The unified Timbro SDK on the company's integration; `application` names the add-on that calls it."""
        self.ensure_one()
        blocker = self._timbro_connection_blocker(application)
        if blocker:
            raise self._timbro_connection_hold(blocker)
        return TimbroClient(
            self._timbro_integration()._credential(),
            application=application,
            max_retries=max_retries,
        )

    def _timbro_admin_client(self, application=None, *, max_retries=None):
        """The admin Timbro SDK on the company's integration, sharing the connection pool and token cache."""
        self.ensure_one()
        blocker = self._timbro_connection_blocker(application)
        if blocker:
            raise self._timbro_connection_hold(blocker)
        return TimbroAdminClient(
            self._timbro_integration()._credential(),
            application=application,
            max_retries=max_retries,
        )

    def _timbro_mark_revoked(self):
        self._timbro_integration()._mark_revoked()

    def _timbro_webhook_events(self):
        """The events the installed Timbro add-ons handle; Timbro sends each one to the company's endpoint."""
        return []

    def _timbro_handle_webhook_event(self, event):
        """Act on a verified event; events are thin, so each add-on refetches what its events name."""
        self.ensure_one()

    def write(self, values):
        if "vat" in values and any(
            company._timbro_integration() and _digits(values["vat"]) != company._timbro_company_tax_id()
            for company in self
        ):
            raise UserError(
                self.env._("Disconnect Timbro before changing the RNC. The integration belongs to this RNC.")
            )
        return super().write(values)

    def _timbro_check_connectable(self):
        """Refuse to connect a company that Timbro cannot serve, or for someone who is not an administrator."""
        self.ensure_one()
        self.env["timbro.integration"]._assert_administrator()
        state = self._timbro_setup_state_value()
        if state == "unsupported":
            raise UserError(self._timbro_setup_copy(state)[0])

    def action_timbro_connect(self):
        """Send the administrator to Timbro to sign in and approve this company's business."""
        self.ensure_one()
        return self.env["timbro.sign.in"]._start(self)

    def _timbro_connect(self, client_id, private_key, key_id):
        """Connect this company with the machine client it registered after an administrator approved it."""
        self.ensure_one()
        self._timbro_check_connectable()
        credential = IntegrationCredential(client_id=client_id, private_key=private_key, key_id=key_id, mode="test")
        try:
            business = TimbroAdminClient(credential).business.retrieve()
        except TimbroError as error:
            raise UserError(self.env["timbro.integration"]._call_error_message(error)) from error
        values = {"client_id": client_id, "private_key": private_key, "key_id": key_id, "mode": "test"}
        self._timbro_save_connection(values, business)
        return True

    def action_timbro_open_workspace(self):
        """Open the company's business in Portal Timbro, in a new tab."""
        self.ensure_one()
        return {"type": "ir.actions.act_url", "url": self._timbro_portal_url(), "target": "new"}

    def action_timbro_switch_to_live(self):
        self.ensure_one()
        self._timbro_switch_to_live()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Live mode"),
                "message": self.timbro_setup_heading,
                "type": "success",
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def _timbro_switch_to_live(self):
        """Use the integration in live mode, once its business approved live mode in Timbro."""
        self.ensure_one()
        self.env["timbro.integration"]._assert_administrator()
        integration = self._timbro_integration()
        if not integration or integration.mode != "test" or integration._blocker():
            raise UserError(self.env._("Only a connected integration in test mode can switch to live mode."))
        credential = dataclasses.replace(integration._credential(), mode="live")
        try:
            business = TimbroAdminClient(credential).business.retrieve()
        except AuthenticationError as error:
            if error.code != "invalid_scope":
                raise UserError(integration._call_error_message(error)) from error
            raise UserError(
                self.env._(
                    "Timbro has not approved live mode for this integration yet. An owner or administrator of your "
                    "business must turn it on in Timbro (%(url)s), under Settings › Integrations.",
                    url=self._timbro_portal_url(TIMBRO_INTEGRATIONS_PATH),
                )
            ) from error
        except TimbroError as error:
            raise UserError(integration._call_error_message(error)) from error
        self._timbro_save_connection({"mode": "live"}, business)
        return True

    def _timbro_save_connection(self, values, business):
        """Store a checked integration, read what Timbro reports, and let each add-on resume its work."""
        if not self.vat and not self._timbro_integration():
            # The administrator chose one business, so a company without an RNC takes that business's.
            self.vat = _digits(business.get("rnc"))
        if _digits(business.get("rnc")) != self._timbro_company_tax_id():
            raise UserError(
                self.env._(
                    "You chose the business with RNC %(business)s, and your company has the RNC %(company)s. "
                    "Remove that integration in Timbro, under Settings › Integrations, and connect again "
                    "choosing the business with RNC %(company)s.",
                    business=_digits(business.get("rnc")),
                    company=self._timbro_company_tax_id(),
                )
            )
        values = {**values, "database_uuid": self._timbro_current_database_uuid(), "state": "connected"}
        integration = self._timbro_integration()
        if integration:
            # Webhooks are per mode, and a copy's endpoint belongs to the original database.
            if integration.is_database_copy:
                integration._forget_webhook()
            integration.write(values)
        else:
            integration = self.env["timbro.integration"].sudo().create({"company_id": self.id, **values})
        integration._apply_business(business)
        integration._register_webhook()
        self._timbro_connected()

    def _timbro_connected(self):
        """Run after the company connects or changes mode; add-ons resume the work they held."""
        self.ensure_one()

    def _timbro_disconnect(self):
        self.ensure_one()
        self._timbro_integration()._disconnect()
        return True

    def _timbro_refresh_readiness(self, *, raise_on_error=False):
        self.ensure_one()
        return self._timbro_integration()._refresh_readiness(raise_on_error=raise_on_error)

    def action_timbro_refresh_readiness(self):
        self.ensure_one()
        self.env["timbro.integration"]._assert_administrator()
        try:
            self._timbro_refresh_readiness(raise_on_error=True)
        except UserError as error:
            # Raising would roll back what the check recorded, such as a credential Timbro refused.
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": self.env._("We could not check the status"),
                    "message": str(error),
                    "type": "danger",
                    "sticky": True,
                    "next": {"type": "ir.actions.client", "tag": "soft_reload"},
                },
            }
        message, level = self._timbro_status_summary()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Status checked"),
                "message": message,
                "type": level,
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def _timbro_status_summary(self):
        """The message and notification level that report this company's status after a check."""
        self.ensure_one()
        return self.timbro_setup_heading, "success" if self.timbro_connection_state == "connected" else "warning"

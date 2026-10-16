# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import dataclasses
import re

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools.i18n import format_list
from timbro_invoices import AuthenticationError, IntegrationCredential, TimbroError

from .client import TimbroClient, api_key_mode
from .timbro_integration import TIMBRO_INTEGRATIONS_URL

SETUP_STATES = [
    ("unsupported", "Unavailable"),
    ("rnc_missing", "RNC missing"),
    ("not_connected", "Not connected"),
    ("database_copy", "Database copy"),
    ("key_rejected", "Key rejected"),
    ("connected", "Connected"),
]


def _digits(value):
    return re.sub(r"\D", "", value or "")


class ResCompany(models.Model):
    _inherit = "res.company"

    timbro_integration_ids = fields.One2many("timbro.integration", "company_id")
    timbro_integration_id = fields.Many2one("timbro.integration", compute="_compute_timbro_integration_id")
    timbro_connection_state = fields.Selection(
        [("not_connected", "Not connected"), ("connected", "Connected"), ("key_rejected", "Key rejected")],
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

    @api.depends("timbro_integration_ids.state")
    def _compute_timbro_connection_state(self):
        for company in self:
            integration = company._timbro_integration()
            company.timbro_connection_state = integration.state if integration else "not_connected"

    @api.depends(
        "account_fiscal_country_id",
        "currency_id",
        "vat",
        "timbro_integration_ids.state",
        "timbro_integration_ids.mode",
        "timbro_integration_ids.database_uuid",
        "timbro_integration_ids.client_id",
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
        if not self.vat:
            return "rnc_missing"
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
        if state == "rnc_missing":
            return (
                self.env._("Add your company's RNC"),
                self.env._("Enter it in your company's details. Odoo fills in the legal name from the DGII."),
            )
        integration = self._timbro_integration()
        if state == "not_connected":
            return (
                self.env._("Connect Odoo to Timbro"),
                self.env._("Sign in to Timbro and choose your business. Odoo starts in test mode."),
            )
        if state == "database_copy":
            return (
                self.env._("This database is a copy"),
                self.env._("This copy does not talk to Timbro. To use it, connect it again."),
            )
        if state == "key_rejected" and integration.credential_kind == "integration":
            return (
                self.env._("Timbro no longer accepts this integration"),
                self.env._("It was disconnected in Timbro. Connect again."),
            )
        if state == "key_rejected":
            return (
                self.env._("Timbro does not accept your API key"),
                self.env._("Create a new key in Timbro, under Developer keys, and paste it here."),
            )
        if integration.mode == "live":
            return (
                self.env._("Connected to Timbro in live mode"),
                self.env._("Timbro works for real: invoices have fiscal value and cards are charged."),
            )
        if integration.credential_kind == "integration":
            return (
                self.env._("Connected to Timbro in test mode"),
                self.env._(
                    "Nothing has fiscal value and no card is charged. To go live, approve live mode in Timbro, "
                    "under Settings › Connections, and switch here."
                ),
            )
        return (
            self.env._("Connected to Timbro in test mode"),
            self.env._("Nothing has fiscal value and no card is charged. To go live, paste a live API key."),
        )

    def _timbro_key_capabilities(self):
        """Timbro's names for the access each installed add-on needs; the API key must have all of them."""
        return []

    def _timbro_key_access(self):
        """The access to choose when creating the API key, such as "Invoices and Payments"."""
        return format_list(self.env, self._timbro_key_capabilities())

    def _timbro_company_tax_id(self):
        self.ensure_one()
        return _digits(self.vat)

    def _timbro_current_database_uuid(self):
        return self.env["timbro.integration"]._current_database_uuid()

    def _timbro_connection_blocker(self):
        """Return why this company cannot call Timbro now, or False."""
        self.ensure_one()
        integration = self._timbro_integration()
        if not integration:
            return self.env._("Connect Odoo to Timbro in Invoicing › Configuration › Settings.")
        return integration._blocker()

    def _timbro_connection_hold(self, reason):
        return self._timbro_integration()._hold(reason)

    def _timbro_client(self, application=None):
        """The Timbro SDK on the company's credential; `application` names the add-on that calls it."""
        self.ensure_one()
        integration = self._timbro_integration()
        blocker = self._timbro_connection_blocker()
        key = integration._credential()
        if blocker or not key:
            raise integration._hold(blocker or self.env._("The API key is missing"))
        return TimbroClient(key, application=application)

    def _timbro_mark_key_rejected(self):
        self._timbro_integration()._mark_key_rejected()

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
            raise UserError(self.env._("Disconnect Timbro before changing the RNC. The API key belongs to this RNC."))
        return super().write(values)

    def _timbro_check_connectable(self):
        """Refuse to connect a company that Timbro cannot serve, or for someone who is not an administrator."""
        self.ensure_one()
        self.env["timbro.integration"]._assert_administrator()
        state = self._timbro_setup_state_value()
        if state == "unsupported":
            raise UserError(self._timbro_setup_copy(state)[0])
        if state == "rnc_missing":
            raise UserError(self.env._("Enter your company's RNC before connecting Timbro."))

    def _timbro_connect(self, key):
        """Connect this company with a pasted Timbro API key."""
        self.ensure_one()
        self._timbro_check_connectable()
        key = (key or "").strip()
        mode = api_key_mode(key)
        if not mode:
            raise UserError(self.env._("That is not a complete Timbro API key. Copy all of it again."))
        values = {"api_key": key, "client_id": False, "private_key": False, "key_id": False, "mode": mode}
        self._timbro_save_connection(values, self._timbro_read_business(key, "api_key"))
        return True

    def _timbro_connect_integration(self, client_id, private_key, key_id):
        """Connect this company with the machine client it registered after an administrator approved it."""
        self.ensure_one()
        self._timbro_check_connectable()
        values = {
            "api_key": False,
            "client_id": client_id,
            "private_key": private_key,
            "key_id": key_id,
            "mode": "test",
        }
        credential = IntegrationCredential(client_id=client_id, private_key=private_key, key_id=key_id, mode="test")
        self._timbro_save_connection(values, self._timbro_read_business(credential, "integration"))
        return True

    def _timbro_switch_to_live(self):
        """Use the integration in live mode, once its business approved live mode in Timbro."""
        self.ensure_one()
        self.env["timbro.integration"]._assert_administrator()
        integration = self._timbro_integration()
        if integration.credential_kind != "integration" or integration.mode != "test" or integration._blocker():
            raise UserError(self.env._("Only a connected integration in test mode can switch to live mode."))
        credential = dataclasses.replace(integration._credential(), mode="live")
        try:
            business = TimbroClient(credential).business.retrieve()
        except AuthenticationError as error:
            if error.code != "invalid_scope":
                raise UserError(integration._call_error_message(error)) from error
            raise UserError(
                self.env._(
                    "Timbro has not approved live mode for this integration yet. In Timbro (%(url)s), an owner or "
                    "administrator of your business clicks Turn on live mode next to it.",
                    url=TIMBRO_INTEGRATIONS_URL,
                )
            ) from error
        except TimbroError as error:
            raise UserError(integration._call_error_message(error)) from error
        self._timbro_save_connection({"mode": "live"}, business)
        return True

    def _timbro_read_business(self, credential, kind):
        """The business a new credential acts for, read before Odoo stores the credential."""
        try:
            return TimbroClient(credential).business.retrieve()
        except TimbroError as error:
            raise UserError(self.env["timbro.integration"]._call_error_message(error, kind=kind)) from error

    def _timbro_save_connection(self, values, business):
        """Store a checked credential, read what Timbro reports, and let each add-on resume its work."""
        if _digits(business.get("rnc")) != self._timbro_company_tax_id():
            business_rnc, company_rnc = _digits(business.get("rnc")), self._timbro_company_tax_id()
            if values.get("client_id"):
                raise UserError(
                    self.env._(
                        "You chose the business with RNC %(business)s, and your company has the RNC %(company)s. "
                        "Remove that integration in Timbro, under Settings › Connections, and connect again "
                        "choosing the business with RNC %(company)s.",
                        business=business_rnc,
                        company=company_rnc,
                    )
                )
            raise UserError(
                self.env._(
                    "The key belongs to the business with RNC %(business)s, and your company has the RNC "
                    "%(company)s. Correct the RNC or paste a key for the business with RNC %(company)s.",
                    business=business_rnc,
                    company=company_rnc,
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
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Status checked"),
                "message": self.timbro_setup_heading,
                "type": "success" if self.timbro_connection_state == "connected" else "warning",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

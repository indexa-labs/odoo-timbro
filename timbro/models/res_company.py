# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import re

from odoo import api, fields, models
from odoo.exceptions import UserError
from timbro_invoices import TimbroError

from .client import TimbroClient, api_key_mode
from .timbro_integration import TIMBRO_WORKSPACE_URL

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
                self.env._("Timbro only works for businesses in the Dominican Republic that use Dominican pesos"),
                self.env._(
                    "To use Timbro, your company's fiscal country must be the Dominican Republic and its "
                    "currency the Dominican peso (DOP)."
                ),
            )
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
                    "An sk_test_ key works in test mode and an sk_live_ key in live mode.",
                    url=TIMBRO_WORKSPACE_URL,
                ),
            )
        if state == "database_copy":
            return (
                self.env._("This database is a copy"),
                self.env._(
                    "This copy does not talk to Timbro. To use it, paste an API key here. Use a key "
                    "different from the original database's so you can revoke them separately."
                ),
            )
        if state == "key_rejected":
            return (
                self.env._("Timbro does not accept your API key"),
                self.env._("Create a new key in Timbro, under Developer keys, and paste it here."),
            )
        if self._timbro_integration().mode == "live":
            return (
                self.env._("Connected to Timbro in live mode"),
                self.env._("Timbro works for real: invoices have fiscal value and cards are charged."),
            )
        return (
            self.env._("Connected to Timbro in test mode"),
            self.env._(
                "Nothing has fiscal or monetary value yet: invoices go to the DGII test environment (TesteCF) "
                "and no card is charged. To work in live mode, paste an sk_live_ key."
            ),
        )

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

    def _timbro_connect(self, key):
        """Connect this company with a pasted Timbro API key."""
        self.ensure_one()
        Integration = self.env["timbro.integration"]
        Integration._assert_administrator()
        state = self._timbro_setup_state_value()
        if state == "unsupported":
            raise UserError(self._timbro_setup_copy(state)[0])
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
            raise UserError(Integration._call_error_message(error)) from error
        if _digits(business.get("rnc")) != self._timbro_company_tax_id():
            raise UserError(
                self.env._(
                    "The key belongs to the business with RNC %(business)s, and your company has the RNC "
                    "%(company)s. Correct the RNC or paste a key for the business with RNC %(company)s.",
                    business=_digits(business.get("rnc")),
                    company=self._timbro_company_tax_id(),
                )
            )
        values = {
            "api_key": key,
            "mode": mode,
            "database_uuid": self._timbro_current_database_uuid(),
            "state": "connected",
        }
        integration = self._timbro_integration()
        if integration:
            if integration.is_database_copy:
                # The endpoint belongs to the original database; this copy registers its own.
                integration._forget_webhook()
            integration.write(values)
        else:
            integration = Integration.sudo().create({"company_id": self.id, **values})
        integration._apply_business(business)
        integration._register_webhook()
        return True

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
        self._timbro_refresh_readiness(raise_on_error=True)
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

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from contextlib import suppress
from datetime import timedelta

from odoo import api, fields, models
from odoo.addons.l10n_do_fiscal.models.res_company import INCOME_TYPES, SETUP_STATES
from odoo.exceptions import UserError
from odoo.tools import format_date
from odoo.tools.safe_eval import safe_eval

from .client import APPLICATION

CONFLICTING_EINVOICE_MODULES = ("l10n_do_edi", "l10n_do_ecf_invoicing", "l10n_do_accounting")
INVOICE_EVENTS = [
    "invoice.accepted",
    "invoice.rejected",
    "invoice.operatorRequired",
    "invoice.ready",
    "invoice.deliverySent",
    "invoice.deliveryFailed",
]
INVOICING_STATES = [
    ("conflict", "Another module installed"),
    ("action_required", "Action required"),
    ("ready", "Ready"),
]
# The Timbro states in which an administrator connects the company, or connects it again.
CONNECT_STATES = ("not_connected", "revoked", "database_copy")
# The setup page's path, with the company the router passes to it as active_id.
SETUP_PATH = "/odoo/{company_id}/dominican-setup"


class ResCompany(models.Model):
    _inherit = "res.company"

    timbro_ecf_sender = fields.Selection(
        [("timbro", "Timbro"), ("odoo", "Odoo")],
        string="e-CF sender",
        default="timbro",
        required=True,
        help="Who emails the e-CF to the customer. Only one of them sends it.",
    )
    timbro_invoicing_state = fields.Selection(
        INVOICING_STATES, string="Electronic invoicing status", compute="_compute_timbro_invoicing"
    )
    timbro_invoicing_heading = fields.Char(compute="_compute_timbro_invoicing")
    timbro_invoicing_help = fields.Text(compute="_compute_timbro_invoicing")
    l10n_do_fiscal_setup_next_step = fields.Selection(selection_add=[("einvoicing", "Electronic Invoicing")])
    # "due" while the company can still invoice with B-series NCFs, so the page may say it is ready.
    l10n_do_timbro_setup_connect_state = fields.Selection(
        [*SETUP_STATES, ("due", "Due")],
        string="Timbro connection setup status",
        compute="_compute_l10n_do_fiscal_setup",
    )
    l10n_do_timbro_setup_connect_hint = fields.Text(
        string="What connecting to Timbro needs", compute="_compute_l10n_do_fiscal_setup"
    )
    l10n_do_timbro_setup_connect_next = fields.Boolean(
        string="Connect to Timbro next", compute="_compute_l10n_do_fiscal_setup"
    )
    l10n_do_timbro_setup_einvoicing_state = fields.Selection(
        [("ready", "Ready"), ("test", "Test"), ("missing", "Missing")],
        string="Electronic invoicing setup status",
        compute="_compute_l10n_do_fiscal_setup",
    )

    def _timbro_conflict_message(self):
        """Why another electronic invoicing module holds back e-CF, or False."""
        # The registry's loaded modules include one waiting for an upgrade or removal, whose code still runs.
        loaded = self.env.registry._init_modules
        name = next((name for name in CONFLICTING_EINVOICE_MODULES if name in loaded), None)
        return name and self.env._(
            "Another electronic invoicing module is installed (%(module)s). Uninstall it so that no invoice is "
            "sent twice.",
            module=self.env["ir.module.module"]._get(name).shortdesc or name,
        )

    @api.depends(
        "timbro_integration_ids.state",
        "timbro_integration_ids.mode",
        "timbro_integration_ids.database_uuid",
        "timbro_integration_ids.invoices_status",
        "timbro_integration_ids.invoices_pending_reason",
    )
    def _compute_timbro_invoicing(self):
        for company in self:
            state = company._timbro_invoicing_state_value()
            heading, help_text = company._timbro_invoicing_copy(state)
            company.timbro_invoicing_state = state
            company.timbro_invoicing_heading = heading
            company.timbro_invoicing_help = help_text

    def _l10n_do_fiscal_issues_ecf(self):
        return super()._l10n_do_fiscal_issues_ecf() or self.timbro_connection_state == "connected"

    @api.depends("timbro_connection_state")
    def _compute_l10n_do_fiscal_issues_ecf(self):
        return super()._compute_l10n_do_fiscal_issues_ecf()

    @api.depends(
        "currency_id",
        "timbro_invoicing_state",
        "timbro_integration_ids.state",
        "timbro_integration_ids.mode",
        "timbro_integration_ids.database_uuid",
        "timbro_integration_ids.invoices_status",
        "timbro_integration_ids.invoices_unready_document_codes",
    )
    def _compute_l10n_do_fiscal_setup(self):
        result = super()._compute_l10n_do_fiscal_setup()
        for company in self:
            invoicing_state = company.timbro_invoicing_state
            # A connected company invoices with e-CF, so it is ready only once Timbro can issue them.
            if (
                company.l10n_do_fiscal_setup_next_step == "done"
                and company._l10n_do_fiscal_issues_ecf()
                and invoicing_state != "ready"
            ):
                company.l10n_do_fiscal_setup_next_step = "einvoicing"
                company.l10n_do_fiscal_setup_ready_message = False
            setup_state = company.timbro_setup_state
            needs_connection = setup_state in CONNECT_STATES
            # Until B-series NCFs are refused, a company that is not connected can still invoice with them, so
            # connecting comes first only then, or when its e-CF wait for Timbro, as in a database copy.
            connect_next = needs_connection and (
                company.l10n_do_fiscal_setup_b_series_refused or company.l10n_do_fiscal_setup_next_step == "einvoicing"
            )
            if connect_next:
                connect_state, connect_hint = "missing", company.timbro_setup_help
            elif needs_connection:
                last_day = company._l10n_do_fiscal_b_series_allowed_through()
                connect_state = "due"
                connect_hint = self.env._(
                    "Connect Odoo to Timbro before %(date)s. From that day, you can only issue electronic invoices.",
                    date=format_date(self.env, last_day + timedelta(days=1)),
                )
                if setup_state != "not_connected":
                    # A revoked approval or a database copy keeps the reason it must connect again.
                    connect_hint = f"{company.timbro_setup_help} {connect_hint}"
            elif setup_state == "connected":
                connect_state, connect_hint = "ready", False
            else:
                connect_state, connect_hint = False, company.timbro_setup_help
            if invoicing_state == "ready":
                einvoicing_state = "test" if company._timbro_integration().mode == "test" else "ready"
            else:
                einvoicing_state = invoicing_state and "missing"
            company.update(
                {
                    "l10n_do_timbro_setup_connect_state": connect_state,
                    "l10n_do_timbro_setup_connect_hint": connect_hint,
                    "l10n_do_timbro_setup_connect_next": connect_next,
                    "l10n_do_timbro_setup_einvoicing_state": einvoicing_state,
                }
            )
        return result

    def _l10n_do_fiscal_setup_ready_message(self):
        if self.timbro_invoicing_state == "ready" and self._timbro_integration().mode == "test":
            return self.env._("You can make test invoices. They have no fiscal value until you switch to live mode.")
        return super()._l10n_do_fiscal_setup_ready_message()

    def _l10n_do_fiscal_setup_leads_past_refusal(self):
        # Connecting ends the refusal, so a refused invoice leads to the page instead of to a contingency.
        return super()._l10n_do_fiscal_setup_leads_past_refusal() or self.l10n_do_timbro_setup_connect_next

    def action_l10n_do_timbro_setup_connect(self):
        """Connect to Timbro from the setup page, which the sign-in then returns to."""
        self.ensure_one()
        return self.env["timbro.sign.in"]._start(self, return_path=SETUP_PATH.format(company_id=self.id))

    def action_l10n_do_timbro_open_settings(self):
        self.ensure_one()
        action = self.env.ref("account.action_account_config")._get_action_dict()
        context = safe_eval(action.get("context") or "{}")
        context["default_company_id"] = self.id
        action["context"] = context
        return action

    def _l10n_do_fiscal_b_series_refusal(self, document_date=None, numbered_on=None):
        refusal = super()._l10n_do_fiscal_b_series_refusal(document_date, numbered_on)
        # Only a document has a type to change: a register passes no date and gives its own advice.
        # While today is allowed, the refusal already asks for the invoice's date to change.
        if (
            refusal
            and document_date
            and self._l10n_do_fiscal_issues_ecf()
            and super()._l10n_do_fiscal_b_series_refusal(numbered_on=numbered_on)
        ):
            return self.env._("%(refusal)s Change the document type to the electronic one.", refusal=refusal)
        if refusal and document_date and self.l10n_do_timbro_setup_connect_next:
            return self.env._("%(refusal)s Connect Odoo to Timbro to issue electronic invoices.", refusal=refusal)
        return refusal

    def _timbro_invoicing_state_value(self):
        """The state of electronic invoicing, or False while the company is not connected to Timbro."""
        self.ensure_one()
        if self._timbro_conflict_message():
            return "conflict"
        if self._timbro_setup_state_value() != "connected":
            return False
        return "ready" if self._timbro_can_issue() else "action_required"

    def _timbro_invoicing_copy(self, state):
        if state == "conflict":
            return self.env._("Another electronic invoicing module is installed"), self._timbro_conflict_message()
        if state == "ready":
            if self._timbro_integration().mode == "live":
                return self.env._("Ready to invoice in live mode"), False
            return self.env._("Ready to invoice in test mode"), False
        if state == "action_required":
            return (
                self._timbro_integration()._invoices_pending_message() or self.env._("Finish the setup in Timbro"),
                self.env._("Finish it in Timbro, then click “Check now”."),
            )
        return False, False

    def _timbro_can_issue(self, document_code=None):
        """Whether Timbro issues electronic invoices for this company, and the given e-CF type if one is named."""
        self.ensure_one()
        integration = self._timbro_integration()
        unready = (integration.invoices_unready_document_codes or "").split(",")
        return integration.invoices_status == "active" and document_code not in unready

    def _timbro_connection_blocker(self, application=None):
        if application == APPLICATION:
            conflict = self._timbro_conflict_message()
            if conflict:
                return conflict
        return super()._timbro_connection_blocker(application)

    def _timbro_invoices_client(self):
        """The Timbro SDK for electronic invoicing."""
        return self._timbro_client(application=APPLICATION)

    def _timbro_save_connection(self, values, business):
        result = super()._timbro_save_connection(values, business)
        self._timbro_fill_company_details(business)
        return result

    def _timbro_fill_company_details(self, business):
        """Fill the company from what its owner declared in Timbro, keeping the details entered here."""
        self.ensure_one()
        company = self.sudo()
        details = business.get("fiscalDetails") or {}
        location = details.get("location") or {}
        # Timbro's place can be a neighborhood; its ancestors name the municipality.
        places = {place["kind"]: place["name"] for place in [*location.get("ancestors", []), location] if place}
        values = {}
        if business.get("legalName") and company.name in (False, "", "My Company"):
            values["name"] = business["legalName"]
        # A DGII municipality code starts with its province's code, which Odoo's Dominican provinces share.
        municipality_code = location.get("municipalityCode")
        province = municipality_code and company.env.ref(f"base.state_DO_{municipality_code[:2]}", False)
        declared = {
            "street": details.get("address"),
            "city": places.get("municipality"),
            "state_id": province and province.id,
            "phone": details.get("phone"),
            "email": details.get("email"),
        }
        for field, value in declared.items():
            if value and not company[field]:
                values[field] = value
        # The declared income type replaces the generic default, as the owner chose it for this business.
        if details.get("defaultIncomeType") in dict(INCOME_TYPES):
            values["l10n_do_fiscal_default_income_type"] = details["defaultIncomeType"]
        if values:
            company.write(values)

    def _timbro_webhook_events(self):
        return [*super()._timbro_webhook_events(), *INVOICE_EVENTS]

    def _timbro_handle_webhook_event(self, event):
        """Refetch the invoice an event names; events are thin."""
        result = super()._timbro_handle_webhook_event(event)
        if event["type"] in {"invoice.deliverySent", "invoice.deliveryFailed"}:
            rows = self.env["l10n_do_timbro.outbox"].search(
                [("company_id", "=", self.id), ("timbro_invoice_id", "=", event["data"]["id"])]
            )
            for row in rows:
                row.move_id._timbro_refresh_delivery(event["data"]["deliveryId"])
        elif event["type"].startswith("invoice."):
            rows = self.env["l10n_do_timbro.outbox"].search(
                [("company_id", "=", self.id), ("timbro_invoice_id", "=", event["data"]["id"])]
            )
            for row in rows:
                # A row locked by the outbox cron is being checked already.
                with suppress(UserError):
                    row._request_reconciliation()
            self._timbro_integration()._refresh_after_event(event)
        return result

    def _timbro_status_summary(self):
        if self.timbro_invoicing_state:
            return self.timbro_invoicing_heading, "success" if self.timbro_invoicing_state == "ready" else "warning"
        return super()._timbro_status_summary()

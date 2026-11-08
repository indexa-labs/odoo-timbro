# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from contextlib import suppress

from odoo import api, fields, models
from odoo.addons.l10n_do_fiscal.models.res_company import INCOME_TYPES
from odoo.exceptions import UserError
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
    timbro_setup_checklist = fields.Html(related="timbro_integration_id.invoices_setup_checklist", sanitize=False)
    l10n_do_fiscal_setup_next_step = fields.Selection(selection_add=[("einvoicing", "Electronic Invoicing")])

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
        "timbro_integration_ids.invoices_status_message",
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

    @api.depends("timbro_invoicing_state")
    def _compute_l10n_do_fiscal_setup(self):
        result = super()._compute_l10n_do_fiscal_setup()
        for company in self:
            # A connected company invoices with e-CF, so it is ready only once Timbro can issue them.
            if (
                company.l10n_do_fiscal_setup_next_step == "done"
                and company._l10n_do_fiscal_issues_ecf()
                and company.timbro_invoicing_state != "ready"
            ):
                company.l10n_do_fiscal_setup_next_step = "einvoicing"
        return result

    def action_l10n_do_timbro_open_settings(self):
        self.ensure_one()
        action = self.env.ref("account.action_account_config")._get_action_dict()
        context = safe_eval(action.get("context") or "{}")
        context["default_company_id"] = self.id
        action["context"] = context
        return action

    def _l10n_do_fiscal_b_series_refusal(self, document_date=None):
        refusal = super()._l10n_do_fiscal_b_series_refusal(document_date)
        # Only a document has a type to change: a register passes no date and gives its own advice.
        # While today is allowed, the refusal already asks for the invoice's date to change.
        if (
            refusal
            and document_date
            and self._l10n_do_fiscal_issues_ecf()
            and super()._l10n_do_fiscal_b_series_refusal()
        ):
            return self.env._("%(refusal)s Change the document type to the electronic one.", refusal=refusal)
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
                self._timbro_integration().invoices_status_message or self.env._("Finish the setup in Timbro"),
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

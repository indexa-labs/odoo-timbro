# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from contextlib import suppress

from odoo import api, fields, models
from odoo.addons.timbro.models.timbro_integration import CONNECTION_HOLD_CODE
from odoo.exceptions import UserError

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
    timbro_conflict_message = fields.Char(compute="_compute_timbro_conflict_message")
    timbro_invoicing_state = fields.Selection(
        INVOICING_STATES, string="Electronic invoicing status", compute="_compute_timbro_invoicing"
    )
    timbro_invoicing_heading = fields.Char(compute="_compute_timbro_invoicing")
    timbro_invoicing_help = fields.Text(compute="_compute_timbro_invoicing")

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
            "Another electronic invoicing module is installed (%(module)s). Uninstall it so that no invoice is "
            "sent twice.",
            module=module.shortdesc or module.name,
        )
        for company in self:
            company.timbro_conflict_message = message or False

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

    def _timbro_invoicing_state_value(self):
        """The state of electronic invoicing, or False while the company is not connected to Timbro."""
        self.ensure_one()
        if self.timbro_conflict_message:
            return "conflict"
        if self._timbro_setup_state_value() != "connected":
            return False
        return "ready" if self._timbro_can_issue() else "action_required"

    def _timbro_invoicing_copy(self, state):
        if state == "conflict":
            return self.env._("Another electronic invoicing module is installed"), self.timbro_conflict_message
        if state == "ready":
            if self._timbro_integration().mode == "live":
                return (
                    self.env._("Ready to invoice in live mode"),
                    self.env._("Your electronic invoices go to the DGII and have fiscal value."),
                )
            return (
                self.env._("Ready to invoice in test mode"),
                self.env._("Invoices go to the DGII's test environment and have no fiscal value."),
            )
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

    def _timbro_has_accepted_ecf(self):
        """Whether the DGII has accepted an e-CF of this company: the setup test invoice or an issued invoice."""
        self.ensure_one()
        if (self._timbro_integration().invoices_test_invoice or {}).get("status") == "accepted":
            return True
        return bool(
            self.env["account.move"]
            .sudo()
            .search_count(
                [("company_id", "=", self.id), ("timbro_invoice_status", "in", ("accepted", "accepted_with_findings"))],
                limit=1,
            )
        )

    def _timbro_onboarding_facts(self):
        """Each setup panel step's completion, read from the company's actual state, by panel action."""
        self.ensure_one()
        return {
            "action_open_step_timbro_connect": self._timbro_setup_state_value() == "connected",
            "action_open_step_timbro_checklist": self._timbro_invoicing_state_value() == "ready",
            "action_open_step_timbro_test_invoice": self._timbro_has_accepted_ecf(),
        }

    def _timbro_invoicing_blocker(self):
        """Return why this company cannot send invoices to Timbro now, or False."""
        self.ensure_one()
        return self.timbro_conflict_message or self._timbro_connection_blocker()

    def _timbro_invoices_client(self):
        """The Timbro SDK for electronic invoicing."""
        self.ensure_one()
        blocker = self._timbro_invoicing_blocker()
        if blocker:
            raise self._timbro_connection_hold(blocker)
        return self._timbro_client(application=APPLICATION)

    def _timbro_save_connection(self, values, business):
        result = super()._timbro_save_connection(values, business)
        details = business.get("fiscalDetails") or {}
        location = details.get("location") or {}
        # Timbro's place can be a neighborhood; its ancestors name the municipality.
        places = {place["kind"]: place["name"] for place in [*location.get("ancestors", []), location] if place}
        self.sudo()._l10n_do_fiscal_fill_missing_details(
            legal_name=business.get("legalName"),
            address=details.get("address"),
            city=places.get("municipality"),
            municipality_code=location.get("municipalityCode"),
            phone=details.get("phone"),
            email=details.get("email"),
            income_type=details.get("defaultIncomeType"),
        )
        return result

    def _timbro_connected(self):
        result = super()._timbro_connected()
        self._timbro_release_held_work()
        return result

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
                row._origin_record()._timbro_refresh_delivery(event["data"]["deliveryId"])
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

    def action_timbro_refresh_readiness(self):
        action = super().action_timbro_refresh_readiness()
        if self.timbro_invoicing_state and action["params"]["type"] != "danger":
            action["params"].update(
                message=self.timbro_invoicing_heading,
                type="warning" if self.timbro_invoicing_state != "ready" else "success",
            )
        return action

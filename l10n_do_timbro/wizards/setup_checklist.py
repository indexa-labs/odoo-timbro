# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import date, timedelta

from odoo import api, fields, models
from odoo.addons.l10n_do_fiscal.wizards.setup_checklist import SETUP_STATES
from odoo.tools import format_date

from ..models.company import CONNECT_STATES


class SetupChecklist(models.TransientModel):
    _inherit = "l10n_do_fiscal.setup.checklist"

    timbro_setup_heading = fields.Char(related="company_id.timbro_setup_heading")
    timbro_invoicing_state = fields.Selection(related="company_id.timbro_invoicing_state")
    timbro_invoicing_heading = fields.Char(related="company_id.timbro_invoicing_heading")
    timbro_invoicing_help = fields.Text(related="company_id.timbro_invoicing_help")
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

    @api.depends(
        "company_id",
        "company_id.currency_id",
        "company_id.timbro_invoicing_state",
        "company_id.timbro_integration_ids.state",
        "company_id.timbro_integration_ids.mode",
        "company_id.timbro_integration_ids.database_uuid",
        "company_id.timbro_integration_ids.invoices_status",
        "company_id.timbro_integration_ids.invoices_unready_document_codes",
    )
    def _compute_l10n_do_fiscal_setup(self):
        result = super()._compute_l10n_do_fiscal_setup()
        for checklist in self:
            company = checklist.company_id
            if not company:
                checklist.update(
                    {
                        "l10n_do_timbro_setup_connect_state": False,
                        "l10n_do_timbro_setup_connect_hint": False,
                        "l10n_do_timbro_setup_connect_next": False,
                        "l10n_do_timbro_setup_einvoicing_state": False,
                    }
                )
                continue
            invoicing_state = company.timbro_invoicing_state
            # A connected company invoices with e-CF, so it is ready only once Timbro can issue them.
            if (
                checklist.l10n_do_fiscal_setup_next_step == "done"
                and company._l10n_do_fiscal_issues_ecf()
                and invoicing_state != "ready"
            ):
                checklist.l10n_do_fiscal_setup_next_step = "einvoicing"
                checklist.l10n_do_fiscal_setup_ready_message = False
            setup_state = company.timbro_setup_state
            needs_connection = setup_state in CONNECT_STATES
            # Until B-series NCFs are refused, a company that is not connected can still invoice with them, so
            # connecting comes first only then, or when its e-CF wait for Timbro, as in a database copy.
            connect_next = needs_connection and (
                checklist.l10n_do_fiscal_setup_b_series_refused
                or checklist.l10n_do_fiscal_setup_next_step == "einvoicing"
            )
            if connect_next:
                connect_state, connect_hint = "missing", company.timbro_setup_help
            elif needs_connection:
                last_day = company._l10n_do_fiscal_b_series_allowed_through()
                connect_state = "due"
                if last_day == date.max:
                    connect_hint = self.env._("Connect Odoo to Timbro to issue electronic invoices.")
                else:
                    connect_hint = self.env._(
                        "Connect Odoo to Timbro before %(date)s to issue electronic invoices.",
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
            checklist.update(
                {
                    "l10n_do_timbro_setup_connect_state": connect_state,
                    "l10n_do_timbro_setup_connect_hint": connect_hint,
                    "l10n_do_timbro_setup_connect_next": connect_next,
                    "l10n_do_timbro_setup_einvoicing_state": einvoicing_state,
                }
            )
        return result

    def _l10n_do_fiscal_setup_ready_message(self, company):
        if company.timbro_invoicing_state == "ready" and company._timbro_integration().mode == "test":
            return self.env._("You can make test invoices. They have no fiscal value until you switch to live mode.")
        return super()._l10n_do_fiscal_setup_ready_message(company)

    def action_l10n_do_timbro_setup_connect(self):
        return self.company_id.action_l10n_do_timbro_setup_connect()

    def action_l10n_do_timbro_open_settings(self):
        return self.company_id.action_l10n_do_timbro_open_settings()

    def action_timbro_open_workspace(self):
        return self.company_id.action_timbro_open_workspace()

    def action_timbro_refresh_readiness(self):
        return self.company_id.action_timbro_refresh_readiness()

    def action_timbro_switch_to_live(self):
        return self.company_id.action_timbro_switch_to_live()

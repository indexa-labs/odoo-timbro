# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models

from .onboarding_onboarding import SETUP_ONBOARDING


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    timbro_ecf_sender = fields.Selection(related="company_id.timbro_ecf_sender", readonly=False)
    timbro_invoicing_state = fields.Selection(related="company_id.timbro_invoicing_state")
    timbro_invoicing_heading = fields.Char(related="company_id.timbro_invoicing_heading")
    timbro_invoicing_help = fields.Text(related="company_id.timbro_invoicing_help")
    timbro_setup_checklist = fields.Html(
        related="company_id.timbro_integration_id.invoices_setup_checklist", sanitize=False
    )
    timbro_setup_panel = fields.Json(compute="_compute_timbro_setup_panel")
    timbro_can_record_sequences = fields.Boolean(related="company_id.timbro_integration_id.can_record_sequences")

    @api.depends("company_id")
    def _compute_timbro_setup_panel(self):
        """The setup steps and their state, until every step is done; steps done in Settings carry no action."""
        onboarding = self.env.ref(SETUP_ONBOARDING, raise_if_not_found=False)
        for settings in self:
            company = settings.company_id
            settings.timbro_setup_panel = False
            if not onboarding or company._timbro_setup_state_value() == "unsupported":
                continue
            values = onboarding.with_company(company)._prepare_rendering_values()
            if values["state"].get("onboarding_state") == "done":
                continue
            Step = self.env["onboarding.onboarding.step"].with_company(company)
            settings.timbro_setup_panel = {
                "title": onboarding.name,
                "steps": [
                    {
                        "id": step.id,
                        "title": step.title,
                        "description": step.description,
                        "state": values["state"][step.id],
                        "action": step.panel_step_open_action_name
                        if getattr(Step, step.panel_step_open_action_name)()["res_model"] != self._name
                        else False,
                    }
                    for step in values["steps"]
                ],
            }

    def action_timbro_send_test_invoice(self):
        self.ensure_one()
        return self.company_id._timbro_integration().action_send_test_invoice()

    def action_timbro_record_sequence(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Record e-NCF sequence"),
            "res_model": "l10n_do_timbro.sequence.record",
            "views": [(False, "form")],
            "target": "new",
            "context": {"default_company_id": self.company_id.id},
        }

    def action_timbro_open_invoices(self):
        return self.env["ir.actions.act_window"]._for_xml_id("account.action_move_out_invoice_type")

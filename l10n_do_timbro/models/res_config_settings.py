# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models
from odoo.exceptions import UserError

from .company import TIMBRO_WORKSPACE_URL


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    timbro_api_key = fields.Char(string="API Key")
    timbro_company_rnc = fields.Char(related="company_id.vat", string="RNC")
    timbro_ecf_sender = fields.Selection(related="company_id.timbro_ecf_sender", readonly=False)
    timbro_setup_state = fields.Selection(related="company_id.timbro_setup_state")
    timbro_setup_heading = fields.Char(related="company_id.timbro_setup_heading")
    timbro_setup_help = fields.Text(related="company_id.timbro_setup_help")
    timbro_last_checked_at = fields.Datetime(related="company_id.timbro_last_checked_at", readonly=True)
    timbro_mode = fields.Selection(related="company_id.timbro_mode")
    timbro_setup_checklist = fields.Html(related="company_id.timbro_setup_checklist", sanitize=False)

    def execute(self):
        self.timbro_api_key = False
        return super().execute()

    def action_timbro_connect(self):
        self.ensure_one()
        key = self.timbro_api_key
        self.timbro_api_key = False
        try:
            with self.env.cr.savepoint():
                self.company_id._timbro_connect(key)
        except UserError as error:
            # Settings save the form before running a button, so raising would roll back the cleared key.
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": self.env._("We could not connect to Timbro"),
                    "message": str(error),
                    "type": "danger",
                    "sticky": True,
                    "next": {"type": "ir.actions.client", "tag": "soft_reload"},
                },
            }

    def action_timbro_disconnect(self):
        self.ensure_one()
        self.company_id._timbro_disconnect()

    def action_timbro_refresh_readiness(self):
        self.ensure_one()
        return self.company_id.action_timbro_refresh_readiness()

    def action_timbro_send_test_invoice(self):
        self.ensure_one()
        return self.company_id.action_timbro_send_test_invoice()

    def action_timbro_open_company(self):
        """Open the company form, where the RNC is entered and looked up in the taxpayer directory."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "res_model": "res.company",
            "res_id": self.company_id.id,
            "views": [(False, "form")],
            "target": "current",
        }

    def action_timbro_open_workspace(self):
        return {"type": "ir.actions.act_url", "url": TIMBRO_WORKSPACE_URL, "target": "new"}

    def action_timbro_open_invoices(self):
        return self.env["ir.actions.act_window"]._for_xml_id("account.action_move_out_invoice_type")

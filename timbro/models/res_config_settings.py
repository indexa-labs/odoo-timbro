# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models

from .timbro_integration import TIMBRO_WORKSPACE_URL


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    timbro_company_rnc = fields.Char(related="company_id.vat", string="RNC")
    timbro_setup_state = fields.Selection(related="company_id.timbro_setup_state")
    timbro_setup_heading = fields.Char(related="company_id.timbro_setup_heading")
    timbro_setup_help = fields.Text(related="company_id.timbro_setup_help")
    timbro_mode = fields.Selection(related="company_id.timbro_integration_id.mode")
    timbro_last_checked_at = fields.Datetime(related="company_id.timbro_integration_id.last_checked_at")

    def action_timbro_connect(self):
        """Send the administrator to Timbro to sign in and approve the connection."""
        self.ensure_one()
        return self.env["timbro.sign.in"]._start(self.company_id)

    def action_timbro_switch_to_live(self):
        self.ensure_one()
        self.company_id._timbro_switch_to_live()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Live mode"),
                "message": self.company_id.timbro_setup_heading,
                "type": "success",
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def action_timbro_disconnect(self):
        self.ensure_one()
        self.company_id._timbro_disconnect()

    def action_timbro_refresh_readiness(self):
        self.ensure_one()
        return self.company_id.action_timbro_refresh_readiness()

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

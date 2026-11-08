# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    timbro_company_rnc = fields.Char(related="company_id.vat", string="RNC")
    timbro_setup_state = fields.Selection(related="company_id.timbro_setup_state")
    timbro_setup_heading = fields.Char(related="company_id.timbro_setup_heading")
    timbro_setup_help = fields.Text(related="company_id.timbro_setup_help")
    timbro_mode = fields.Selection(related="company_id.timbro_integration_id.mode")
    timbro_last_checked_at = fields.Datetime(related="company_id.timbro_integration_id.last_checked_at")
    timbro_other_company_ids = fields.Many2many(
        "res.company", string="Other companies", compute="_compute_timbro_other_company_ids"
    )

    @api.depends("company_id")
    def _compute_timbro_other_company_ids(self):
        """The administrator's other companies Timbro can serve; each connects to its own business."""
        for settings in self:
            others = self.env.user.company_ids - settings.company_id
            settings.timbro_other_company_ids = others.filtered(
                lambda company: company.timbro_setup_state != "unsupported"
            )

    def action_timbro_connect(self):
        self.ensure_one()
        return self.company_id.action_timbro_connect()

    def action_timbro_switch_to_live(self):
        self.ensure_one()
        return self.company_id.action_timbro_switch_to_live()

    def action_timbro_disconnect(self):
        self.ensure_one()
        self.company_id._timbro_disconnect()

    def action_timbro_refresh_readiness(self):
        self.ensure_one()
        return self.company_id.action_timbro_refresh_readiness()

    def action_timbro_open_workspace(self):
        self.ensure_one()
        return self.company_id.action_timbro_open_workspace()

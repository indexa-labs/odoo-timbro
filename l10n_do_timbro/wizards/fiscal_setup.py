# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.tools.safe_eval import safe_eval


class DominicanFiscalSetup(models.TransientModel):
    _inherit = "l10n_do_fiscal.setup"

    timbro_issues_ecf = fields.Boolean(compute="_compute_timbro_issues_ecf")

    @api.depends("company_id", "company_id.timbro_connection_state")
    def _compute_timbro_issues_ecf(self):
        for setup in self:
            setup.timbro_issues_ecf = setup.company_id._l10n_do_fiscal_issues_ecf()

    def action_open_timbro_settings(self):
        self.ensure_one()
        action = self.env.ref("account.action_account_config")._get_action_dict()
        context = safe_eval(action.get("context") or "{}")
        context["default_company_id"] = self.company_id.id
        action["context"] = context
        return action

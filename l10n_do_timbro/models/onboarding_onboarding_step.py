# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models


class OnboardingOnboardingStep(models.Model):
    _inherit = "onboarding.onboarding.step"

    @api.model
    def action_open_step_timbro_company(self):
        """The company form, where the RNC is entered and looked up in the DGII taxpayer directory."""
        return {
            "type": "ir.actions.act_window",
            "res_model": "res.company",
            "res_id": self.env.company.id,
            "views": [(False, "form")],
            "target": "current",
        }

    @api.model
    def action_open_step_timbro_connect(self):
        return self._timbro_settings_action()

    @api.model
    def action_open_step_timbro_checklist(self):
        return self._timbro_settings_action()

    @api.model
    def action_open_step_timbro_test_invoice(self):
        """Settings send the test e-CF with a test key; a live key has no test, so its first invoice is real."""
        if self.env.company._timbro_integration().mode == "live":
            return self.action_open_step_create_invoice()
        return self._timbro_settings_action()

    @api.model
    def _timbro_settings_action(self):
        action = self.env["ir.actions.act_window"]._for_xml_id("account.action_account_config")
        action["context"] = {"module": "account", "bin_size": False}
        return action

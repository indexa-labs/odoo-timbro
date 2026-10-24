# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models


class AccountJournal(models.Model):
    _inherit = "account.journal"

    def _get_onboarding_action_data(self):
        """Open the unified Dominican setup from a Dominican sales journal's onboarding step."""
        self.ensure_one()
        if self.country_code != "DO":
            return super()._get_onboarding_action_data()
        data = super()._get_onboarding_action_data()
        data["title"] = self.env._("Dominican Accounting Setup")
        data["action"]["context"] = {
            **(data["action"].get("context") or {}),
            "default_company_id": self.company_id.id,
        }
        return data

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models


class AccountJournal(models.Model):
    _inherit = "account.journal"

    def _get_onboarding_action_data(self):
        """A Dominican sales journal's e-invoicing step opens the settings, where the administrator connects Timbro."""
        self.ensure_one()
        if self.country_code != "DO":
            return super()._get_onboarding_action_data()
        return {
            "title": self.env._("E-Invoicing Settings"),
            "action": self.env.ref("account.action_account_config")._get_action_dict(),
        }

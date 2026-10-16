# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import models

SETUP_ONBOARDING = "l10n_do_timbro.onboarding_onboarding_timbro_setup"


class OnboardingOnboarding(models.Model):
    _inherit = "onboarding.onboarding"

    def _prepare_rendering_values(self):
        """Read the setup panel's step states from the company instead of stored progress.

        A revoked integration reopens its step, and rendering writes nothing: the panel renders inside read-only
        requests. Visiting a step or closing the panel never marks it done.
        """
        self.ensure_one()
        if self != self.env.ref(SETUP_ONBOARDING, raise_if_not_found=False):
            return super()._prepare_rendering_values()
        facts = self.env.company._timbro_onboarding_facts()
        state = {
            step.id: "done" if facts.get(step.panel_step_open_action_name) else "not_done" for step in self.step_ids
        }
        if all(value == "done" for value in state.values()):
            state["onboarding_state"] = "done"
        return {
            "close_method": self.panel_close_action_name,
            "close_model": "onboarding.onboarding",
            "steps": self.step_ids,
            "state": state,
            "text_completed": self.text_completed,
        }

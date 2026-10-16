from unittest.mock import patch

from odoo import Command
from odoo.addons.l10n_do_fiscal.tests.common import SUN LABS_PAYLOAD, fake_taxpayer_directory, payload_response
from odoo.addons.timbro.wizards.timbro_sign_in import TimbroSignIn
from odoo.tests import HttpCase, TransactionCase, tagged

from .common import API_KEY, business, dominican_company, fake_timbro

SUN LABS_RNC = "133662574"


def panel(env):
    return env["res.config.settings"].create({}).timbro_setup_panel


def step_states(env):
    return [step["state"] for step in panel(env)["steps"]]


@tagged("post_install", "-at_install")
class TimbroSetupPanelTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env, cls.company, _journal, _tax = dominican_company(cls.env, name="Colmado nuevo", vat=False)

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))

    def test_steps_follow_the_company_and_reopen_when_timbro_refuses_the_key(self):
        self.assertEqual(step_states(self.env), ["not_done"] * 4)
        self.company.vat = SUN LABS_RNC
        self.timbro.business = business(rnc=SUN LABS_RNC, invoices="pending")
        self.company._timbro_connect(API_KEY)
        self.assertEqual(step_states(self.env), ["done", "done", "not_done", "not_done"])

        self.timbro.business = business(rnc=SUN LABS_RNC)
        self.company._timbro_refresh_readiness()
        self.company._timbro_integration().action_send_test_invoice()
        self.assertFalse(panel(self.env), "a finished setup hides the panel")

        self.company._timbro_mark_key_rejected()
        self.assertEqual(step_states(self.env), ["done", "not_done", "not_done", "done"])

    def test_steps_done_in_settings_have_no_link(self):
        self.assertEqual(
            [step["action"] for step in panel(self.env)["steps"]],
            ["action_open_step_timbro_company", False, False, False],
        )
        self.company.vat = SUN LABS_RNC
        self.timbro.business = business(rnc=SUN LABS_RNC)
        self.company._timbro_connect(API_KEY.replace("sk_test_", "sk_live_"))
        self.assertEqual(
            panel(self.env)["steps"][3]["action"],
            "action_open_step_timbro_test_invoice",
            "a live key has no test e-CF, so the step opens a new invoice",
        )

    def test_a_company_outside_the_dominican_republic_has_no_panel(self):
        self.company.account_fiscal_country_id = self.env.ref("base.us")
        self.assertFalse(panel(self.env))


@tagged("post_install", "-at_install")
class TimbroSetupTourTests(HttpCase):
    def test_the_setup_tour_walks_a_new_company_to_its_first_test_ecf(self):
        _env, company, _journal, _tax = dominican_company(self.env, name="Colmado nuevo", vat=False)
        self.env.ref("base.user_admin").write({"company_ids": [Command.link(company.id)], "company_id": company.id})
        timbro = self.enterContext(fake_timbro())
        timbro.business = business(rnc=SUN LABS_RNC)
        # The administrator approves in Timbro at once, and Timbro sends them back to Odoo's callback.
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", self.base_url())
        authorization_url = TimbroSignIn._authorization_url
        self.enterContext(
            patch.object(
                self.registry["timbro.sign.in"],
                "_authorization_url",
                lambda sign_in, endpoint: timbro.approve(authorization_url(sign_in, endpoint)),
            )
        )
        with fake_taxpayer_directory({SUN LABS_RNC: payload_response(SUN LABS_PAYLOAD)}):
            self.start_tour(
                "/odoo/accounting",
                "l10n_do_timbro_setup_tour",
                code="odoo.startTour('l10n_do_timbro_setup_tour', {mode: 'manual', robot: true})",
                login="admin",
            )
        self.assertEqual(company.vat, SUN LABS_RNC)
        self.assertEqual(company.timbro_setup_state, "connected")
        self.assertEqual(company._timbro_integration().credential_kind, "integration")
        self.assertEqual(company._timbro_integration().invoices_test_invoice["status"], "accepted")

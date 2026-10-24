# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo.addons.timbro.tests.common import connect_timbro, fake_timbro, sign_in, timbro_company
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TimbroProviderSetupTests(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env, self.company = timbro_company(self.env)
        self.provider = self.env["payment.provider"].search(
            [("code", "=", "timbro"), ("company_id", "=", self.company.id)]
        )
        self.provider.ensure_one()

    def _available(self, report=None):
        return self.env["payment.provider"]._find_available_providers(
            self.company.id, self.company.partner_id.id, 100.0, currency_id=self.company.currency_id.id, report=report
        )

    def test_signing_in_publishes_checkout_in_test_mode(self):
        self.assertFalse(self.provider.is_published)
        timbro = self.enterContext(fake_timbro())

        sign_in(self.company, timbro)

        self.assertRecordValues(self.provider, [{"is_published": True, "is_live": False}])
        self.assertIn(self.provider, self._available())

    def test_customers_see_checkout_only_while_timbro_lets_the_business_collect(self):
        self.provider.is_published = True
        self.assertNotIn(self.provider, self._available(), "a company that is not connected cannot collect")

        connect_timbro(self.company, payments_status="pending")
        report = {}
        self.assertNotIn(self.provider, self._available(report))
        self.assertEqual(
            report["providers"][self.provider],
            {"available": False, "reason": "Timbro does not let this company collect payments yet"},
        )

        self.company._timbro_integration().payments_status = "active"
        self.assertIn(self.provider, self._available())

        self.company._timbro_integration().database_uuid = "another-database"
        self.assertNotIn(self.provider, self._available(), "a database copy does not collect")

    def test_the_provider_shows_the_payments_status_timbro_last_reported(self):
        connect_timbro(self.company, payments_status="pending")
        self.assertEqual(self.provider.timbro_payments_status, "pending")

        self.company._timbro_integration().payments_status = "active"

        self.assertEqual(self.provider.timbro_payments_status, "active")

    def test_payment_onboarding_names_checkout_for_a_dominican_peso_company(self):
        self.assertEqual(self.company.onboarding_payment_module, "timbro")
        _env, foreign = timbro_company(self.env, name="Foreign shop", vat=False, country_code=False)
        self.assertNotEqual(foreign.onboarding_payment_module, "timbro")

    def test_payment_onboarding_signs_in_then_publishes_the_connected_provider(self):
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://erp.example.com")
        self.enterContext(fake_timbro())

        # Odoo's `_start_payment_onboarding` installs the module first, which tests cannot do; it then calls this.
        action = self.provider.action_start_onboarding()
        self.assertEqual(action["type"], "ir.actions.act_url")
        self.assertIn("code_challenge", action["url"])
        self.assertFalse(self.provider.is_published)

        connect_timbro(self.company)
        action = self.provider.action_start_onboarding()
        self.assertEqual((action["res_model"], action["res_id"]), ("payment.provider", self.provider.id))
        self.assertTrue(self.provider.is_published)

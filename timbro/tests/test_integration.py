from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged

from ..models.client import TimbroRefusal, describe_error, error_text
from .common import API_KEY, business, connect_timbro, fake_timbro, refusal, routed_to, timbro_company

EVENTS = ["payment.succeeded"]


@tagged("post_install", "-at_install")
class TimbroIntegrationTests(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://odoo.example")
        self.env, self.company = timbro_company(self.env)
        self.timbro = self.enterContext(fake_timbro())
        # Which events Timbro delivers depends on the add-ons installed; these tests pin one.
        self.enterContext(
            patch.object(self.registry["res.company"], "_timbro_webhook_events", lambda self: list(EVENTS))
        )

    def _connect(self, **values):
        self.timbro.business = business(**values)
        self.company._timbro_connect(API_KEY)
        return self.company._timbro_integration()

    def test_connecting_stores_the_credential_and_what_timbro_reports(self):
        self.assertEqual(self.company.timbro_connection_state, "not_connected")
        self.assertEqual(self.company.timbro_setup_state, "not_connected")

        integration = self._connect(invoices="pending")

        self.assertRecordValues(
            integration,
            [
                {
                    "company_id": self.company.id,
                    "mode": "test",
                    "state": "connected",
                    "invoices_status": "pending",
                    "payments_status": "active",
                }
            ],
        )
        self.assertEqual(integration._credential(), API_KEY)
        self.assertEqual(integration.database_uuid, self.company._timbro_current_database_uuid())
        self.assertTrue(integration.last_checked_at)
        self.assertEqual(self.company.timbro_connection_state, "connected")
        self.assertEqual(self.company.timbro_setup_heading, "Connected to Timbro in test mode")
        self.assertFalse(self.company._timbro_connection_blocker())

    def test_a_company_has_one_integration(self):
        self._connect()
        self._connect()
        self.assertEqual(self.env["timbro.integration"].sudo().search_count([("company_id", "=", self.company.id)]), 1)

    def test_a_key_of_another_business_is_refused(self):
        self.timbro.business = business(rnc="101010101")
        with self.assertRaisesRegex(UserError, "belongs to the business with RNC 101010101"):
            self.company._timbro_connect(API_KEY)
        self.assertFalse(self.company._timbro_integration())

    def test_an_incomplete_key_is_refused_before_calling_timbro(self):
        with self.assertRaisesRegex(UserError, "not a complete Timbro API key"):
            self.company._timbro_connect("sk_test")
        self.assertFalse(self.company._timbro_integration())

    def test_a_company_without_an_rnc_or_pesos_cannot_connect(self):
        self.company.vat = False
        with self.assertRaisesRegex(UserError, "Enter your company's RNC"):
            self.company._timbro_connect(API_KEY)
        self.assertEqual(self.company.timbro_setup_state, "rnc_missing")

        self.company.vat = "131793916"
        self.company.currency_id = self.env.ref("base.USD")
        with self.assertRaisesRegex(UserError, "works only for companies in the Dominican Republic"):
            self.company._timbro_connect(API_KEY)
        self.assertEqual(self.company.timbro_setup_state, "unsupported")

    def test_only_an_administrator_changes_the_connection(self):
        accountant = new_test_user(self.env, login="timbro-accountant", groups="account.group_account_manager")
        with self.assertRaises(AccessError):
            self.company.with_user(accountant)._timbro_connect(API_KEY)
        integration = self._connect()
        with self.assertRaises(AccessError):
            self.company.with_user(accountant)._timbro_disconnect()
        with self.assertRaises(AccessError):
            self.company.with_user(accountant).action_timbro_refresh_readiness()
        self.assertTrue(integration.exists())

    def test_the_credential_stays_out_of_reach_of_users_and_cannot_be_edited(self):
        integration = self._connect()
        accountant = new_test_user(self.env, login="timbro-accountant", groups="account.group_account_manager")
        accountant.company_ids |= self.company
        as_accountant = integration.with_user(accountant).with_context(allowed_company_ids=self.company.ids)

        self.assertEqual(as_accountant.mode, "test")
        for secret in ("api_key", "webhook_secret", "webhook_token"):
            with self.assertRaises(AccessError):
                as_accountant.read([secret])
        with self.assertRaises(AccessError):
            as_accountant.write({"mode": "live"})
        admin = new_test_user(self.env, login="timbro-admin", groups="base.group_system")
        admin.company_ids |= self.company
        with self.assertRaises(AccessError):
            integration.with_user(admin).with_context(allowed_company_ids=self.company.ids).write({"mode": "live"})

    def test_the_rnc_cannot_change_while_connected(self):
        self._connect()
        with self.assertRaisesRegex(UserError, "Disconnect Timbro before changing the RNC"):
            self.company.vat = "101010101"
        self.company.vat = "131-79-3916"
        self.company._timbro_disconnect()
        self.company.vat = "101010101"

    def test_a_rejected_key_blocks_calls_until_a_new_one_is_pasted(self):
        integration = self._connect()
        with routed_to(lambda request: refusal(401, "invalid_api_key")):
            self.assertFalse(self.company._timbro_refresh_readiness())
        self.assertEqual(integration.state, "key_rejected")
        self.assertEqual(self.company.timbro_connection_state, "key_rejected")
        self.assertEqual(self.company.timbro_setup_state, "key_rejected")
        self.assertIn("does not accept your API key", self.company._timbro_connection_blocker())
        with self.assertRaises(TimbroRefusal) as caught:
            self.company._timbro_client()
        self.assertEqual(caught.exception.code, "connection_not_ready")
        self.assertTrue(caught.exception.retryable)

        self._connect()
        self.assertEqual(self.company.timbro_connection_state, "connected")
        self.assertFalse(self.company._timbro_connection_blocker())

    def test_a_refused_key_is_reported_and_remembered_when_checking_the_status(self):
        self._connect()
        with routed_to(lambda request: refusal(401, "invalid_api_key")):
            notification = self.company.action_timbro_refresh_readiness()
        self.assertEqual(notification["params"]["type"], "danger")
        self.assertIn("does not accept this API key", notification["params"]["message"])
        self.assertEqual(self.company.timbro_setup_state, "key_rejected")

    def test_a_copied_database_does_not_call_timbro_until_it_is_connected_again(self):
        integration = self._connect()
        original_token = integration.webhook_token
        [original_endpoint] = self.timbro.webhook_endpoints
        integration.write({"database_uuid": "another-database"})

        self.assertTrue(integration.is_database_copy)
        self.assertEqual(self.company.timbro_setup_state, "database_copy")
        self.assertIn("This database is a copy", self.company._timbro_connection_blocker())
        with self.assertRaises(TimbroRefusal):
            self.company._timbro_client()

        self.company._timbro_connect(API_KEY)

        integration = self.company._timbro_integration()
        self.assertFalse(integration.is_database_copy)
        self.assertEqual(self.company.timbro_setup_state, "connected")
        self.assertNotEqual(integration.webhook_token, original_token)
        # The original database keeps its endpoint: the copy only registers its own.
        self.assertIn(original_endpoint, self.timbro.webhook_endpoints)
        self.assertEqual(len(self.timbro.webhook_endpoints), 2)

    def test_https_registers_a_webhook_endpoint_of_the_company_and_http_does_not(self):
        integration = self._connect()
        [endpoint] = self.timbro.webhook_endpoints.values()
        self.assertEqual(endpoint["url"], f"https://odoo.example/timbro/webhook/{integration.webhook_token}")
        self.assertEqual(endpoint["enabledEvents"], EVENTS)
        self.assertEqual(integration.webhook_endpoint_id, endpoint["id"])
        self.assertTrue(integration.webhook_secret)

        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "http://localhost:8069")
        integration = self._connect()
        self.assertEqual(self.timbro.webhook_endpoints, {})
        self.assertFalse(integration.webhook_token)

    def test_disconnecting_forgets_the_credential_and_removes_the_webhook_endpoint(self):
        self._connect()
        self.assertEqual(len(self.timbro.webhook_endpoints), 1)

        self.company._timbro_disconnect()

        self.assertEqual(self.timbro.webhook_endpoints, {})
        self.assertFalse(self.company._timbro_integration())
        self.assertEqual(self.company.timbro_connection_state, "not_connected")
        self.assertIn("Connect Odoo to Timbro", self.company._timbro_connection_blocker())
        with self.assertRaises(TimbroRefusal):
            self.company._timbro_client()

    def test_the_status_follows_the_business_when_checked_again_and_by_the_cron(self):
        integration = self._connect(invoices="pending", payments="inactive")
        self.assertEqual((integration.invoices_status, integration.payments_status), ("pending", "inactive"))

        self.timbro.business = business()
        notification = self.company.action_timbro_refresh_readiness()
        self.assertEqual(notification["params"]["type"], "success")
        self.assertEqual((integration.invoices_status, integration.payments_status), ("active", "active"))

        self.timbro.business = business(invoices="unavailable", payments="pending")
        self.env["timbro.integration"]._cron_refresh_readiness()
        self.assertEqual((integration.invoices_status, integration.payments_status), ("unavailable", "pending"))

    def test_the_cron_skips_an_integration_whose_key_was_rejected(self):
        integration = self._connect(invoices="pending")
        integration._mark_key_rejected()
        self.timbro.business = business()
        self.env["timbro.integration"]._cron_refresh_readiness()
        self.assertEqual(integration.invoices_status, "pending")

    def test_connect_in_settings_clears_the_key_and_explains_a_refusal(self):
        settings = self.env["res.config.settings"].create({"timbro_api_key": "sk_live_" + "a" * 20})
        self.timbro.business = business(rnc="101010101")

        notification = settings.action_timbro_connect_api_key()

        self.assertEqual(notification["params"]["type"], "danger")
        self.assertIn("belongs to the business with RNC 101010101", notification["params"]["message"])
        self.assertFalse(settings.timbro_api_key)
        self.assertEqual(settings.timbro_setup_state, "not_connected")

    def test_connect_in_settings_connects_the_company_and_shows_its_mode(self):
        settings = self.env["res.config.settings"].create({"timbro_api_key": API_KEY})

        settings.action_timbro_connect_api_key()

        self.assertEqual(settings.timbro_setup_state, "connected")
        self.assertEqual(settings.timbro_mode, "test")
        self.assertTrue(settings.timbro_last_checked_at)
        settings.action_timbro_disconnect()
        self.assertEqual(settings.timbro_setup_state, "not_connected")

    def test_a_stored_integration_is_a_connected_company(self):
        connect_timbro(self.company, mode="live")
        self.assertEqual(self.company.timbro_connection_state, "connected")
        self.assertEqual(self.company.timbro_setup_heading, "Connected to Timbro in live mode")

    def test_a_refusal_is_told_in_the_language_of_the_user_with_the_catalog_of_its_add_on(self):
        self.env["res.lang"]._activate_lang("es_ES")
        self.env["ir.module.module"].search([("name", "=", "timbro")])._update_translations(filter_lang="es_ES")
        hold = self.company._timbro_connection_hold("Sin clave")

        message, action = describe_error(hold, self.env(context=dict(self.env.context, lang="es_ES")))

        self.assertEqual(message, "Sin clave")
        self.assertEqual(action, "Odoo la envía cuando la integración con Timbro vuelva a estar lista.")
        self.assertEqual(
            error_text(hold, self.env(context=dict(self.env.context, lang="es_ES"))),
            "Sin clave. Odoo la envía cuando la integración con Timbro vuelva a estar lista.",
        )

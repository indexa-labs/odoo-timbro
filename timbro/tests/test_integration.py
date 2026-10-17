from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged

from ..models.client import TimbroRefusal, describe_error, error_text
from .common import CLIENT_ID, business, connect_signed_in, connect_timbro, fake_timbro, timbro_company

EVENTS = ["invoice.accepted", "payment.succeeded", "refund.succeeded"]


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
        connect_signed_in(self.company)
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
        self.assertEqual((integration._credential().client_id, integration._credential().mode), (CLIENT_ID, "test"))
        self.assertEqual(integration.database_uuid, self.company._timbro_current_database_uuid())
        self.assertTrue(integration.last_checked_at)
        self.assertEqual(self.company.timbro_connection_state, "connected")
        self.assertEqual(self.company.timbro_setup_heading, "Connected to Timbro in test mode")
        self.assertFalse(self.company._timbro_connection_blocker())

    def test_a_company_has_one_integration(self):
        self._connect()
        self._connect()
        self.assertEqual(self.env["timbro.integration"].sudo().search_count([("company_id", "=", self.company.id)]), 1)

    def test_a_company_without_an_rnc_takes_the_rnc_of_the_business_it_connects(self):
        self.company.vat = False
        self.assertEqual(self.company.timbro_setup_state, "not_connected", "Odoo asks for no RNC before connecting")
        connect_signed_in(self.company)
        self.assertEqual(self.company.vat, "131793916")
        self.assertEqual(self.company.timbro_setup_state, "connected")

    def test_a_company_without_pesos_cannot_connect(self):
        self.company.currency_id = self.env.ref("base.USD")
        with self.assertRaisesRegex(UserError, "works only for companies in the Dominican Republic"):
            connect_signed_in(self.company)
        self.assertEqual(self.company.timbro_setup_state, "unsupported")

    def test_only_an_administrator_changes_the_connection(self):
        accountant = new_test_user(self.env, login="timbro-accountant", groups="account.group_account_manager")
        with self.assertRaises(AccessError):
            connect_signed_in(self.company.with_user(accountant))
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
        for secret in ("private_key", "webhook_secret", "webhook_token"):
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

    def test_a_revoked_integration_blocks_calls_until_the_company_connects_again(self):
        integration = self._connect()
        approved = self.timbro.clients.pop(CLIENT_ID)
        self.assertFalse(self.company._timbro_refresh_readiness())
        self.assertEqual(integration.state, "revoked")
        self.assertEqual(self.company.timbro_connection_state, "revoked")
        self.assertEqual(self.company.timbro_setup_state, "revoked")
        self.assertIn("no longer accepts this integration", self.company._timbro_connection_blocker())
        with self.assertRaises(TimbroRefusal) as caught:
            self.company._timbro_client()
        self.assertEqual(caught.exception.code, "connection_not_ready")
        self.assertTrue(caught.exception.retryable)

        self.timbro.clients[CLIENT_ID] = approved
        self._connect()
        self.assertEqual(self.company.timbro_connection_state, "connected")
        self.assertFalse(self.company._timbro_connection_blocker())

    def test_a_revocation_is_reported_and_remembered_when_checking_the_status(self):
        self._connect()
        del self.timbro.clients[CLIENT_ID]
        notification = self.company.action_timbro_refresh_readiness()
        self.assertEqual(notification["params"]["type"], "danger")
        self.assertIn("no longer accepts this integration", notification["params"]["message"])
        self.assertEqual(self.company.timbro_setup_state, "revoked")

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

        connect_signed_in(self.company)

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
        self.assertEqual(endpoint["enabledEvents"], EVENTS, "one endpoint for every family Timbro granted")

        granted = patch.object(
            self.registry["timbro.integration"], "_granted_families", lambda self: {"invoices", "refunds"}
        )
        with granted:
            integration = self._connect()
        [endpoint] = self.timbro.webhook_endpoints.values()
        self.assertEqual(endpoint["enabledEvents"], ["invoice.accepted", "refund.succeeded"])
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

    def test_the_cron_skips_a_revoked_integration(self):
        integration = self._connect(invoices="pending")
        integration._mark_revoked()
        self.timbro.business = business()
        self.env["timbro.integration"]._cron_refresh_readiness()
        self.assertEqual(integration.invoices_status, "pending")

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

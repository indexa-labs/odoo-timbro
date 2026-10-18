from unittest.mock import patch

from odoo.tests.common import TransactionCase, tagged

from .common import business, connect_signed_in, fake_timbro, timbro_company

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

import json
from unittest.mock import patch

from odoo.tests import HttpCase, tagged
from timbro_invoices.testing import invoice_event, sign_webhook

from .common import WEBHOOK_SECRET, connect_signed_in, fake_timbro, timbro_company


@tagged("post_install", "-at_install")
class TimbroWebhookTests(HttpCase):
    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://odoo.example")
        self.env, self.company = timbro_company(self.env)
        self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        self.enterContext(
            patch.object(self.registry["res.company"], "_timbro_webhook_events", lambda self: ["invoice.accepted"])
        )
        connect_signed_in(self.company)
        self.token = self.company._timbro_integration().webhook_token

    def _deliver(self, event, *, token=None, secret=WEBHOOK_SECRET):
        body = json.dumps(event).encode()
        return self.url_open(
            f"/timbro/webhook/{token or self.token}",
            data=body,
            headers={**sign_webhook(body, secret, webhook_id=event["id"]), "Content-Type": "application/json"},
            method="POST",
        )

    def test_a_signed_event_reaches_the_company_whose_endpoint_received_it(self):
        event = invoice_event(
            "invoice.accepted", "00000000-0000-4000-8000-000000000001", id="01930000-0000-7000-8000-000000000101"
        )
        with patch.object(self.registry["res.company"], "_timbro_handle_webhook_event", autospec=True) as handle:
            self.assertEqual(self._deliver(event).status_code, 204)
        company, delivered = handle.call_args.args
        self.assertEqual(company, self.company)
        self.assertEqual(delivered["id"], "01930000-0000-7000-8000-000000000101")

    def test_a_signed_retained_invoice_event_normalizes_its_connection_id(self):
        event = invoice_event("invoice.accepted", "00000000-0000-4000-8000-000000000001")
        event["apiVersion"] = "2026-09-08"
        event["data"]["sourceConnectionId"] = event["data"].pop("integrationId")
        with patch.object(self.registry["res.company"], "_timbro_handle_webhook_event", autospec=True) as handle:
            self.assertEqual(self._deliver(event).status_code, 204)
        delivered = handle.call_args.args[1]
        self.assertEqual(delivered["apiVersion"], "2026-09-08")
        self.assertEqual(delivered["data"]["integrationId"], "01930000-0000-7000-8000-000000000004")
        self.assertNotIn("sourceConnectionId", delivered["data"])

    def test_an_event_signed_with_another_secret_is_refused(self):
        event = invoice_event(
            "invoice.accepted", "00000000-0000-4000-8000-000000000001", id="01930000-0000-7000-8000-000000000102"
        )
        with patch.object(self.registry["res.company"], "_timbro_handle_webhook_event", autospec=True) as handle:
            self.assertEqual(self._deliver(event, secret="whsec_" + "b" * 44).status_code, 400)
        handle.assert_not_called()

    def test_an_unknown_endpoint_is_not_found(self):
        event = invoice_event(
            "invoice.accepted", "00000000-0000-4000-8000-000000000001", id="01930000-0000-7000-8000-000000000103"
        )
        self.assertEqual(self._deliver(event, token="unknown").status_code, 404)

    def test_disconnecting_stops_the_endpoint_from_being_found(self):
        self.company._timbro_disconnect()
        event = invoice_event(
            "invoice.accepted", "00000000-0000-4000-8000-000000000001", id="01930000-0000-7000-8000-000000000104"
        )
        self.assertEqual(self._deliver(event).status_code, 404)

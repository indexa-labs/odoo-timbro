import json
from unittest.mock import patch

from odoo import Command
from odoo.tests import HttpCase, tagged
from timbro_invoices.testing import invoice_event, sign_webhook

from .common import API_KEY, WEBHOOK_SECRET, dominican_company, fake_timbro


@tagged("post_install", "-at_install")
class TimbroWebhookTests(HttpCase):
    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://odoo.example")
        self.env, self.company, self.journal, self.tax = dominican_company(self.env)
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        self.company._timbro_connect(API_KEY)

    def _deliver(self, event, secret=WEBHOOK_SECRET):
        body = json.dumps(event).encode()
        token = self.company.sudo().timbro_webhook_token
        return self.url_open(
            f"/timbro/webhook/{token}",
            data=body,
            headers={**sign_webhook(body, secret, webhook_id=event["id"]), "Content-Type": "application/json"},
            method="POST",
        )

    def test_a_signed_invoice_event_makes_odoo_check_that_invoice_again(self):
        [endpoint] = self.timbro.webhook_endpoints.values()
        self.assertEqual(
            endpoint["url"], f"https://odoo.example/timbro/webhook/{self.company.sudo().timbro_webhook_token}"
        )
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": self.company.l10n_do_final_consumer_partner_id.id,
                "invoice_line_ids": [Command.create({"name": "Café", "price_unit": 100, "tax_ids": self.tax.ids})],
            }
        )
        move.action_post()
        outbox = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])
        outbox._cron_drain()
        self.assertEqual(outbox.state, "succeeded")
        event = invoice_event("invoice.accepted", outbox.timbro_invoice_id, id="evt_odoo_native_1")

        self.assertEqual(self._deliver(event, secret="whsec_" + "b" * 44).status_code, 400)
        outbox.invalidate_recordset()
        self.assertEqual(outbox.state, "succeeded")

        self.assertEqual(self._deliver(event).status_code, 204)
        outbox.invalidate_recordset()
        self.assertEqual(outbox.state, "retry")

    def test_disconnecting_removes_the_webhook_endpoint(self):
        self.company._timbro_disconnect()
        self.assertEqual(self.timbro.webhook_endpoints, {})
        self.assertFalse(self.company.sudo().timbro_webhook_token)

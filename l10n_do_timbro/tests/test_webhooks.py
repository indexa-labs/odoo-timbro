import json
from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.tests import HttpCase, tagged
from timbro_invoices.testing import invoice_event, sign_webhook

from .common import WEBHOOK_SECRET, business, connect_signed_in, dominican_company, fake_timbro


@tagged("post_install", "-at_install")
class TimbroWebhookTests(HttpCase):
    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://odoo.example")
        self.env, self.company, self.journal, self.tax = dominican_company(self.env)
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        connect_signed_in(self.company)

    def _deliver(self, event, secret=WEBHOOK_SECRET):
        body = json.dumps(event).encode()
        token = self.company._timbro_integration().webhook_token
        return self.url_open(
            f"/timbro/webhook/{token}",
            data=body,
            headers={**sign_webhook(body, secret, webhook_id=event["id"]), "Content-Type": "application/json"},
            method="POST",
        )

    def test_a_signed_invoice_event_makes_odoo_check_that_invoice_again(self):
        [endpoint] = self.timbro.webhook_endpoints.values()
        self.assertEqual(
            endpoint["url"], f"https://odoo.example/timbro/webhook/{self.company._timbro_integration().webhook_token}"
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
        event = invoice_event("invoice.accepted", outbox.timbro_invoice_id, id="01930000-0000-7000-8000-000000000111")

        self.assertEqual(self._deliver(event, secret="whsec_" + "b" * 44).status_code, 400)
        outbox.invalidate_recordset()
        self.assertEqual(outbox.state, "succeeded")

        self.assertEqual(self._deliver(event).status_code, 204)
        outbox.invalidate_recordset()
        self.assertEqual(outbox.state, "retry")

    def test_an_invoice_answer_for_the_test_invoice_updates_it(self):
        self.timbro.invoice_overrides = {"status": "processing"}
        integration = self.company._timbro_integration()
        integration.action_send_test_invoice()
        invoice_id = integration.invoices_test_invoice["id"]
        self.assertEqual(integration.invoices_test_invoice["status"], "processing")

        self.timbro.invoices[invoice_id]["status"] = "accepted"
        self.assertEqual(
            self._deliver(
                invoice_event("invoice.accepted", invoice_id, id="01930000-0000-7000-8000-000000000112")
            ).status_code,
            204,
        )

        integration.invalidate_recordset()
        self.assertEqual(integration.invoices_test_invoice["status"], "accepted")

    def test_an_invoice_answer_checks_what_is_missing_again_but_not_for_every_event(self):
        self.timbro.business = business(live={"E32": ["sequence_missing"]})
        integration = self.company._timbro_integration()
        integration.write({"last_checked_at": fields.Datetime.now() - timedelta(minutes=5)})
        event = invoice_event(
            "invoice.accepted", "00000000-0000-4000-8000-000000000999", id="01930000-0000-7000-8000-000000000113"
        )

        self.assertEqual(self._deliver(event).status_code, 204)
        integration.invalidate_recordset()
        self.assertEqual(integration.invoices_setup_progress["live"]["items"][0]["code"], "sequence_required")

        self.timbro.business = business(live={})
        self.assertEqual(self._deliver({**event, "id": "01930000-0000-7000-8000-000000000114"}).status_code, 204)
        integration.invalidate_recordset()
        self.assertEqual(integration.invoices_setup_progress["live"]["items"][0]["code"], "sequence_required")

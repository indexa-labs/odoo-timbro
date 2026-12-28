"""Companies with their own RNCs share one Odoo database, each connected to its own Timbro business."""

import json
from unittest.mock import patch

from odoo import Command
from odoo.addons.l10n_do_fiscal.tests.common import record_ecf_only_date
from odoo.addons.timbro.tests.common import invoice_event
from odoo.exceptions import RedirectWarning
from odoo.tests.common import HttpCase, tagged
from odoo.tools import BinaryBytes
from timbro_sdk.testing import sign_webhook

from .common import ISSUER_TAX_ID, business, dominican_company, fake_timbro, sign_in

HARDWARE_RNC = "101010101"
BAKERY_RNC = "133662574"
BUYER_RNC = "101850043"


@tagged("post_install", "-at_install")
class TimbroSeveralCompaniesTests(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        _env, cls.colmado, *_books = dominican_company(env, "Colmado Timbro", ISSUER_TAX_ID)
        _env, cls.hardware, *_books = dominican_company(env, "Ferretería del Cibao", HARDWARE_RNC)
        _env, cls.bakery, *_books = dominican_company(env, "Panadería La Esquina", BAKERY_RNC)

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())
        self.timbro.businesses[HARDWARE_RNC] = business(rnc=HARDWARE_RNC)
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://erp.example.com")
        # The administrator connects each company in turn, and each sign-in names its company's RNC. The bakery waits.
        sign_in(self.colmado, self.timbro)
        sign_in(self.hardware, self.timbro)

    def _sale(self, company, partner=None, document_type=None):
        env = company.env
        values = {
            "move_type": "out_invoice",
            "journal_id": env["account.journal"]
            .search([("company_id", "=", company.id), ("type", "=", "sale")], limit=1)
            .id,
            "partner_id": (partner or company.l10n_do_final_consumer_partner_id).id,
            "invoice_line_ids": [
                Command.create(
                    {
                        "name": "Café",
                        "quantity": 1,
                        "price_unit": 100,
                        "tax_ids": env["account.chart.template"].with_company(company).ref("tax_18_sale").ids,
                    }
                )
            ],
        }
        if document_type:
            values["l10n_latam_document_type_id"] = document_type.id
        return env["account.move"].create(values)

    def _posted_sale(self, company):
        move = self._sale(company)
        move.action_post()
        return move

    def _row(self, move):
        return self.env["l10n_do_timbro.outbox"].sudo().search([("move_id", "=", move.id)])

    def _drain(self):
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

    def _deliver(self, company, event):
        """Timbro posts `event` to the webhook endpoint it registered for `company`."""
        integration = company._timbro_integration().sudo()
        body = json.dumps(event).encode()
        response = self.url_open(
            f"/timbro/webhook/{integration.webhook_token}",
            data=body,
            headers={
                **sign_webhook(body, integration.webhook_secret, webhook_id=event["id"]),
                "Content-Type": "application/json",
            },
            method="POST",
        )
        self.env.invalidate_all()
        return response

    def test_each_company_issues_through_its_own_business_and_hears_only_its_own_events(self):
        colmado, hardware = self.colmado._timbro_integration(), self.hardware._timbro_integration()
        self.assertNotEqual(colmado.client_id, hardware.client_id)
        self.assertNotEqual(colmado.sudo().webhook_token, hardware.sudo().webhook_token)

        colmado_sale, hardware_sale = self._posted_sale(self.colmado), self._posted_sale(self.hardware)
        self._drain()

        # Timbro issued each invoice for the business whose credential sent it, and each business numbered its
        # own first e-NCF, so both companies hold the same number in one database.
        for move in (colmado_sale, hardware_sale):
            self.assertEqual(self._row(move).state, "succeeded")
            self.assertEqual(self.timbro.invoices[move.timbro_invoice_id]["issuerTaxId"], move.company_id.vat)
        self.assertEqual([colmado_sale.name, hardware_sale.name], ["E320000000001", "E320000000001"])

        accepted = invoice_event(
            "invoice.accepted", hardware_sale.timbro_invoice_id, id="event_0123456789abcdefghjkmnp1"
        )
        self.assertEqual(self._deliver(self.hardware, accepted).status_code, 204)
        self.assertEqual(self._row(hardware_sale).state, "retry")
        self.assertEqual(self._row(colmado_sale).state, "succeeded")

        # An endpoint touches only its own company's invoices, even when an event names another one.
        stray = invoice_event("invoice.accepted", colmado_sale.timbro_invoice_id, id="event_0123456789abcdefghjkmnp2")
        self.assertEqual(self._deliver(self.hardware, stray).status_code, 204)
        self.assertEqual(self._row(colmado_sale).state, "succeeded")

        # Timbro serves an invoice only to its own business, so the check reads it with the hardware store's key.
        self._drain()
        self.assertEqual(self._row(hardware_sale).state, "succeeded")
        self.assertEqual(hardware_sale.timbro_invoice_status, "accepted")

    def test_a_company_not_connected_keeps_the_b_series(self):
        buyer = self.env["res.partner"].create({"name": "Cliente con RNC", "vat": BUYER_RNC})

        def proposed(company):
            return [
                self._sale(company, partner).l10n_latam_document_type_id.doc_code_prefix
                for partner in (buyer, company.l10n_do_final_consumer_partner_id)
            ]

        self.assertEqual(proposed(self.colmado), ["E31", "E32"])
        self.assertEqual(proposed(self.bakery), ["B01", "B02"])

        e32 = self.env["l10n_latam.document.type"]._timbro_for_code("32")
        with self.assertRaises(RedirectWarning) as raised:
            self._sale(self.bakery, document_type=e32).action_post()
        self.assertIn("Connect Odoo to Timbro", raised.exception.args[0])

        authorization = (
            self.bakery.env["l10n_do_fiscal.ncf.authorization"]
            .sudo()
            .create(
                {
                    "company_id": self.bakery.id,
                    "document_type_id": self.env.ref("l10n_do_fiscal.b02_ncf").id,
                    "sequence_start": 1,
                    "sequence_end": 100,
                    "authorized_on": "2020-01-01",
                    "valid_through": "2099-12-31",
                    "authority_reference": "DGII-TEST",
                }
            )
        )
        authorization.evidence_file = BinaryBytes(b"%PDF", filename="dgii.pdf")
        authorization.action_activate()
        record_ecf_only_date(self.bakery.sudo())
        bakery_sale = self._posted_sale(self.bakery)
        self._posted_sale(self.colmado)
        self._drain()

        self.assertEqual(bakery_sale._l10n_do_get_ncf(), "B0200000001")
        self.assertFalse(self._row(bakery_sale))
        self.assertEqual([invoice["issuerTaxId"] for invoice in self.timbro.invoices.values()], [ISSUER_TAX_ID])

    def test_another_e_invoicing_module_holds_every_company_until_it_is_uninstalled(self):
        queued = [self._posted_sale(self.colmado), self._posted_sale(self.hardware)]

        with patch.object(self.env.registry, "_init_modules", self.env.registry._init_modules | {"l10n_do_accounting"}):
            for company in (self.colmado, self.hardware):
                self.assertEqual(company._timbro_invoicing_state_value(), "conflict")
                with self.assertRaises(RedirectWarning):
                    self._sale(company).action_post()
            self._drain()
            self.assertEqual(self.timbro.created, [])
            self.assertEqual([self._row(move).state for move in queued], ["pending", "pending"])

        self._drain()
        self.assertEqual([self._row(move).state for move in queued], ["succeeded", "succeeded"])
        self.assertEqual(
            [self.timbro.invoices[move.timbro_invoice_id]["issuerTaxId"] for move in queued],
            [ISSUER_TAX_ID, HARDWARE_RNC],
        )

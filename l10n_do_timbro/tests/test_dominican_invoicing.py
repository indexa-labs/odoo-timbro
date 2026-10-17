import json
from datetime import datetime
from unittest.mock import patch

from odoo import Command
from odoo.addons.timbro.models.client import TimbroRefusal
from odoo.exceptions import AccessError, RedirectWarning, UserError
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged

from .common import PDF, XML, business, connect_signed_in, dominican_company, fake_timbro, problem


@tagged("post_install", "-at_install")
class TimbroDominicanInvoicingTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env, cls.company, cls.journal, cls.tax = dominican_company(cls.env)
        cls.invoice_user = new_test_user(
            cls.env,
            login="timbro-do-invoice-user",
            groups="account.group_account_invoice",
            company_id=cls.company.id,
            company_ids=[Command.set(cls.company.ids)],
        )

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        connect_signed_in(self.company)

    def _sale(self, lines, partner=None):
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": (partner or self.company.l10n_do_final_consumer_partner_id).id,
                "invoice_line_ids": [
                    Command.create({"name": name, "quantity": 1, "price_unit": price, "tax_ids": self.tax.ids})
                    for name, price in lines
                ],
            }
        )

    def _posted_sale(self, partner=None):
        move = self._sale([("Café", 100)], partner)
        move.action_post()
        return move

    def _row(self, move):
        return self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])

    def _drain(self):
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

    def _fiscal_files(self, move):
        attachments = (
            self.env["ir.attachment"]
            .sudo()
            .search([("res_model", "=", "account.move"), ("res_id", "=", move.id), ("timbro_file_kind", "!=", False)])
        )
        return {attachment.timbro_file_kind: attachment.raw.content for attachment in attachments}

    def test_connect_keeps_the_private_key_out_of_reach_of_invoice_users(self):
        integration = self.company._timbro_integration()
        self.assertEqual(self.company.timbro_invoicing_state, "ready")
        with self.assertRaises(AccessError):
            integration.with_user(self.invoice_user).read(["private_key"])

    def test_invoices_wait_until_timbro_activates_them(self):
        self.timbro.business = business(
            invoices="pending",
            requirements=[{"code": "signing_certificate_required", "owner": "merchant", "blocks": ["invoices"]}],
        )
        connect_signed_in(self.company)
        self.assertEqual(self.company.timbro_invoicing_state, "action_required")
        with self.assertRaisesRegex(RedirectWarning, "You still need to finish setting up your business"):
            self._posted_sale()

        self.timbro.business = business()
        self._posted_sale()
        self.assertEqual(self.company.timbro_invoicing_state, "ready")

    def test_an_e_cf_type_without_numbering_waits_while_the_others_issue(self):
        self.timbro.business = business(unready_types=("E31",))
        self.company._timbro_refresh_readiness()
        self._posted_sale()
        buyer = self.env["res.partner"].create(
            {"name": "Cliente con RNC", "vat": "101010101", "country_id": self.env.ref("base.do").id}
        )
        with self.assertRaisesRegex(UserError, "Timbro cannot issue E31 yet"):
            self._posted_sale(buyer)

    def test_consumer_invoice_is_issued_once_as_e32_with_its_files(self):
        first = self._posted_sale()
        second = self._posted_sale()
        self.assertEqual(first.l10n_latam_document_type_id.code, "32")
        self.assertEqual(first.name, f"* {first.id}")

        self._drain()
        self._drain()

        self.assertEqual([request["type"] for request in self.timbro.created], ["E32", "E32"])
        self.assertEqual(first.name, "E320000000001")
        self.assertEqual(second.name, "E320000000002")
        self.assertEqual(first._l10n_do_get_ncf(), first.name)
        self.assertEqual(first.timbro_invoice_status, "accepted")
        self.assertEqual(self._fiscal_files(first), {"xml": XML, "pdf": PDF})
        names = first.env["ir.attachment"].sudo().search([("res_id", "=", first.id), ("timbro_file_kind", "!=", False)])
        self.assertEqual(sorted(names.mapped("name")), ["E320000000001.pdf", "E320000000001.xml"])
        html = self.env["ir.actions.report"]._render_qweb_html("account.account_invoices", first.ids)[0]
        self.assertIn(first.name, html.decode())

    def test_timbro_dates_are_stored_in_utc_and_compared_as_moments(self):
        move = self._posted_sale()
        self._drain()
        self.assertEqual(move.timbro_signed_at, datetime(2026, 10, 1, 12, 0))
        self.assertEqual(move.timbro_accepted_at, datetime(2026, 10, 1, 12, 0))

        row = self._row(move)
        projection = self.timbro.invoices[move.timbro_invoice_id]
        row._apply_projection({**projection, "acceptedAt": "2026-10-01T08:00:00-04:00"})
        with self.assertRaisesRegex(TimbroRefusal, "acceptance date"):
            row._apply_projection({**projection, "acceptedAt": "2026-10-01T12:00:01Z"})

    def test_only_a_connected_company_proposes_e_cf(self):
        buyer = self.env["res.partner"].create({"name": "Cliente con RNC", "vat": "101850043"})
        consumer = self.company.l10n_do_final_consumer_partner_id

        def proposed():
            return [
                self._sale([("Café", 100)], partner).l10n_latam_document_type_id.doc_code_prefix
                for partner in (buyer, consumer)
            ]

        self.assertEqual(proposed(), ["E31", "E32"])
        self.company._timbro_switch_to_live()
        self.assertEqual(proposed(), ["E31", "E32"])
        self.company._timbro_mark_revoked()
        self.assertEqual(proposed(), ["B01", "B02"])

    def test_taxpayer_invoice_is_issued_as_e31_to_the_buyer(self):
        buyer = self.env["res.partner"].create(
            {
                "name": "Cliente con RNC",
                "vat": "101010101",
                "street": "Calle El Conde 1",
                "city": "Santo Domingo",
                "country_id": self.env.ref("base.do").id,
                "email": "cuentas-por-pagar-del-departamento-de-contabilidad@una-empresa-con-nombre-largo.com.do",
            }
        )
        move = self._posted_sale(buyer)
        self.assertEqual(move.l10n_latam_document_type_id.code, "31")

        self._drain()

        self.assertEqual(self.timbro.created[0]["buyer"]["taxId"], "101010101")
        self.assertEqual(self.timbro.created[0]["buyer"]["address"], "Calle El Conde 1, Santo Domingo")
        self.assertNotIn("email", self.timbro.created[0]["buyer"])
        self.assertEqual(move.name, "E310000000001")
        self.assertEqual(set(self._fiscal_files(move)), {"xml", "pdf"})

    def test_a_long_line_label_becomes_an_e_cf_item_name_that_fits(self):
        label = (
            "Emisión de comprobantes electrónicos para República Dominicana: de 01/09/2025 a 30/09/2025 (1 mes)\n"
            "Plan anual"
        )
        move = self._sale([(label, 100)])
        move.action_post()
        description = json.loads(self._row(move).payload_json)["items"][0]["description"]
        self.assertLessEqual(len(description), 80)
        self.assertTrue(description.startswith("Emisión de comprobantes electrónicos para República Dominicana"))
        self.assertTrue(description.endswith("…"))
        self.assertEqual(move.invoice_line_ids.name, label)

    def test_timbro_emails_the_accepted_e_cf_and_odoo_never_does(self):
        buyer = self.env["res.partner"].create(
            {
                "name": "Cliente con RNC",
                "vat": "101010101",
                "email": "compras@cliente.do",
                "country_id": self.env.ref("base.do").id,
            }
        )
        move = self._posted_sale(buyer)
        self._drain()
        sender = self.env["account.move.send"]
        self.assertEqual(sender._get_default_sending_methods(move), ["timbro"])
        with self.assertRaisesRegex(UserError, "Timbro emails the e-CF"):
            sender._generate_and_send_invoices(move, sending_methods=["email"])

        sender._generate_and_send_invoices(move, sending_methods=["timbro"])

        [delivery] = self.timbro.deliveries.values()
        self.assertEqual(delivery["recipientEmail"], "compras@cliente.do")
        self.assertEqual(delivery["attachments"], {"pdf": True, "xml": True})
        self.assertEqual(move.timbro_delivery_state, "submitted")
        self.timbro.delivery_state = "delivered"
        self.company._timbro_handle_webhook_event(
            {
                "type": "invoice.deliverySent",
                "data": {"id": move.timbro_invoice_id, "deliveryId": move.timbro_delivery_id},
            }
        )
        self.assertEqual(move.timbro_delivery_state, "delivered")

    def test_a_refused_invoice_is_blocked_and_never_resent(self):
        self.timbro.refusal = problem(422, "validation_failed")
        move = self._posted_sale()
        self._drain()
        row = self._row(move)
        self.assertEqual(row.state, "blocked")
        self.assertEqual(row.last_error_code, "validation_failed")
        self.assertIn("Timbro rejected these fields (validation_failed): /x", row.last_error_message)
        self.assertEqual(move.timbro_invoice_status, "blocked")
        attempts = row.attempt_count
        self._drain()
        self.assertEqual(row.attempt_count, attempts)

    def test_connecting_fills_the_company_from_what_it_declared_in_timbro(self):
        self.company.write({"street": False, "city": False, "state_id": False, "phone": False, "email": False})
        self.timbro.business = {
            **business(),
            "fiscalDetails": {
                "commercialName": "Colmado",
                "address": "Calle El Conde 1",
                "location": {
                    "municipalityCode": "010100",
                    "name": "Piantini",
                    "kind": "barrio",
                    "ancestors": [
                        {"name": "República Dominicana", "kind": "country"},
                        {"name": "Distrito Nacional", "kind": "national_district"},
                        {"name": "Santo Domingo de Guzmán", "kind": "municipality"},
                    ],
                },
                "phone": "+18095550101",
                "email": "facturas@colmado.do",
                "defaultIncomeType": "02",
            },
        }
        connect_signed_in(self.company)
        self.assertEqual(self.company.name, "Colmado Timbro")
        self.assertEqual(self.company.street, "Calle El Conde 1")
        self.assertEqual(self.company.city, "Santo Domingo de Guzmán")
        self.assertEqual(self.company.state_id, self.env.ref("base.state_DO_01"))
        self.assertEqual(self.company.email, "facturas@colmado.do")
        self.assertEqual(self.company.l10n_do_fiscal_default_income_type, "02")

    def test_an_e_cf_issued_before_timbro_keeps_its_number_and_is_never_sent(self):
        self.company._timbro_disconnect()
        move = self._sale([("Café", 100)])
        move.l10n_latam_document_type_id = self.env.ref("l10n_do.ecf_32")
        move._timbro_import_issued_document(
            "E320000000123", security_code="ABC123", verification_url="https://fc.dgii.gov.do/eCF/ConsultaTimbreFC"
        )
        move.action_post()
        self.assertEqual(move.name, "E320000000123")
        self.assertEqual(move.timbro_invoice_status, "imported")
        self.assertEqual(move.timbro_security_code, "ABC123")
        self.assertFalse(self._row(move))

        connect_signed_in(self.company)
        reversal = (
            self.env["account.move.reversal"]
            .with_context(active_model="account.move", active_ids=move.ids)
            .create({"journal_id": move.journal_id.id, "reason": "Devolución"})
        )
        note = self.env["account.move"].browse(reversal.refund_moves()["res_id"])
        note.action_post()
        wire = json.loads(self._row(note).payload_json)
        self.assertNotIn("originalInvoiceId", wire)
        self.assertEqual(
            wire["externalOriginal"],
            {"fiscalNumber": "E320000000123", "issuedOn": move.invoice_date.isoformat(), "total": "118.00"},
        )

    def test_a_usd_invoice_carries_the_rate_odoo_booked_and_needs_one(self):
        move = self._sale([("Consultoría", 100)])
        move.currency_id = self.env.ref("base.USD")
        with self.assertRaisesRegex(UserError, "no exchange rate for USD"), self.env.cr.savepoint():
            move.action_post()
        move.invoice_currency_rate = 1 / 61.1477
        move.action_post()
        self.assertEqual(json.loads(self._row(move).payload_json)["exchangeRate"], {"rate": "61.1477"})

    def test_taxable_sale_sends_net_prices_whose_itbis_matches_odoo(self):
        move = self._sale([("Queso", 45.99), ("Pan", 8.75)])
        move.action_post()
        wire = json.loads(self._row(move).payload_json)
        self.assertEqual([item["unitPrice"] for item in wire["items"]], ["45.9900", "8.7500"])
        self.assertTrue(all(item["tax"] == {"kind": "itbis_18", "included": False} for item in wire["items"]))
        self.assertEqual(wire["expectedTotals"]["tax"], "9.85")
        self.assertAlmostEqual(move.amount_tax, 9.85, places=2)
        self.assertAlmostEqual(move.amount_total, 64.59, places=2)

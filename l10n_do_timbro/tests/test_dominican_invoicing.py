import json
from decimal import Decimal
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged
from timbro_invoices import testing

from .common import BILLING_KEY, SOURCE_ID, custody_readiness, numbering_readiness


def fiscal_number(sequence, document_type="32"):
    return f"E{document_type}{sequence:010d}"


def accepted_projection(sequence, request, *, buyer=None):
    invoice_id = f"00000000-0000-4000-8000-{sequence:012d}"
    invoice_type = request["type"]
    if invoice_type not in {"E31", "E32", "E33", "E34", "E45"}:
        items = None
        payment_terms = None
    else:
        items = [
            {
                "id": item.get("id") or f"line-{index}",
                "description": item["description"],
                "quantity": item["quantity"],
                "unit": item["unit"],
                "kind": item["kind"],
                "unitPrice": item["unitPrice"],
                "tax": item["tax"],
                "legalTip": item.get("legalTip", False),
            }
            for index, item in enumerate(request["items"], start=1)
        ]
        terms = request["paymentTerms"]
        payment_terms = {"type": terms["type"]}
        if terms["type"] == "immediate":
            payment_terms["allocations"] = terms.get("allocations", [])
        elif terms["type"] == "credit":
            payment_terms["dueOn"] = terms["dueOn"]
    if buyer is None:
        request_buyer = request.get("buyer")
        if request_buyer and request_buyer.get("kind"):
            buyer = request_buyer
        elif request_buyer and request_buyer.get("taxId"):
            buyer = {"kind": "domestic", "taxId": request_buyer["taxId"], "legalName": request_buyer["legalName"]}
        elif request_buyer and request_buyer.get("foreignId"):
            buyer = {
                "kind": "foreign",
                "foreignId": request_buyer["foreignId"],
                "legalName": request_buyer["legalName"],
            }
        elif invoice_type == "E32":
            buyer = {"kind": "anonymous"}
    return {
        "id": invoice_id,
        "invoiceReference": request["invoiceReference"],
        "type": invoice_type,
        "environment": "sandbox",
        "issuerTaxId": "131793916",
        "currency": request["currency"],
        "buyer": buyer,
        "governmentEligibility": request.get("governmentEligibility"),
        "items": items,
        "paymentTerms": payment_terms,
        "source": {**request["source"], "contentSha256": "d" * 64},
        "status": "accepted",
        "latestEvent": None,
        "fiscalIdentity": {"type": request["type"], "eNcf": fiscal_number(sequence, request["type"][1:])},
        "acceptedAt": "2026-09-25T15:30:00Z",
        "files": {
            "xml": {
                "status": "ready",
                "sha256": "a" * 64,
                "byteLength": 9,
                "mediaType": "application/xml",
            },
            "pdf": {"status": "notApplicable"},
        },
        "diagnostics": [],
    }


class FakeTimbro:
    def __init__(self):
        self.rejects_key = False
        self.rejects_request = False
        self.issued = []
        self.requests = []
        self.source_connection_id = SOURCE_ID
        self.retained = {}

    @property
    def invoices(self):
        return self

    def client(self, key):
        return self

    def numbering_readiness(self):
        projection = numbering_readiness(ready=("31", "32", "33", "34", "41"))
        projection["source_connection_id"] = self.source_connection_id
        return projection

    def certificate_custody_readiness(self):
        return custody_readiness()

    def issue(self, payload):
        if self.rejects_key:
            raise testing.api_error(401, "api_key_invalid")
        if self.rejects_request:
            raise testing.api_error(
                422,
                "validation_failed",
                problems=({"path": "/x", "code": "invalid", "message": "Invoice request is invalid"},),
            )
        self.issued.append(payload["invoiceReference"])
        self.requests.append(payload)
        buyer = None
        if payload["type"] in {"E33", "E34"}:
            original = self.retained.get(payload["originalInvoiceId"])
            buyer = original.get("buyer") if original else None
        projection = accepted_projection(len(self.issued), payload, buyer=buyer)
        self.retained[projection["id"]] = projection
        return projection

    create = issue

    def retrieve(self, invoice_id):
        return self.retained[invoice_id]

    def find_invoice(self, invoice_reference):
        return next(
            (invoice for invoice in self.retained.values() if invoice["invoiceReference"] == invoice_reference),
            None,
        )

    def download_xml(self, invoice_id):
        return testing.invoice_xml_download(b"<signed/>", invoice_id=invoice_id, file_sha256="a" * 64)


@tagged("post_install", "-at_install")
class TimbroDominicanInvoicingTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        cls.company = cls.env["res.company"].create(
            {
                "name": "Colmado Timbro",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
                "vat": "131793916",
            }
        )
        cls.env.user.company_ids |= cls.company
        cls.env["account.chart.template"].try_loading("do", cls.company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=cls.company.ids))
        cls.company = cls.company.with_env(cls.env)
        cls.journal = cls.env["account.journal"].search(
            [
                ("company_id", "=", cls.company.id),
                ("type", "=", "sale"),
            ],
            limit=1,
        )
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)
        cls.tax = cls.chart.ref("tax_18_sale")
        cls.invoice_user = new_test_user(
            cls.env,
            login="timbro-do-invoice-user",
            groups="account.group_account_invoice",
            company_id=cls.company.id,
            company_ids=[Command.set(cls.company.ids)],
        )

    def setUp(self):
        super().setUp()
        self.timbro = FakeTimbro()
        patcher = patch.object(type(self.company), "_timbro_new_client", side_effect=self.timbro.client)
        patcher.start()
        self.addCleanup(patcher.stop)
        commit = patch.object(self.env.cr, "commit", lambda: None)
        commit.start()
        self.addCleanup(commit.stop)
        self.company._timbro_connect(BILLING_KEY)

    def _draft_invoice(self):
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": self.company.timbro_final_consumer_partner_id.id,
                "invoice_line_ids": [
                    (0, 0, {"name": "Café", "quantity": 1, "price_unit": 100, "tax_ids": [(6, 0, self.tax.ids)]})
                ],
            }
        )

    def _posted_invoice(self):
        move = self._draft_invoice()
        move.action_post()
        return move

    def _row(self, move):
        return self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])

    def test_income_type_stays_immutable_after_posted_invoice_returns_to_draft(self):
        move = self._draft_invoice().with_user(self.invoice_user)
        self.assertEqual(move.country_code, "DO")
        move.write({"l10n_do_fiscal_income_type": "02"})
        move.action_post()
        self.assertTrue(move.posted_before)
        source = self._row(move).ensure_one()
        self.assertEqual(json.loads(source.payload_json)["incomeType"], "02")

        move.button_draft()
        self.assertEqual(move.state, "draft")
        self.assertTrue(move.posted_before)
        with self.assertRaises(UserError):
            move.write({"l10n_do_fiscal_income_type": "04"})
        self.assertEqual(move.l10n_do_fiscal_income_type, "02")
        move.write({"l10n_do_fiscal_income_type": "02"})
        self.assertEqual(json.loads(source.payload_json)["incomeType"], "02")

        first_post_draft = self._draft_invoice().with_user(self.invoice_user)
        self.assertEqual(first_post_draft.country_code, "DO")
        self.assertFalse(first_post_draft.posted_before)
        first_post_draft.write({"l10n_do_fiscal_income_type": "04"})
        self.assertEqual(first_post_draft.l10n_do_fiscal_income_type, "04")

    def _drain(self):
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

    def test_request_timbro_refuses_is_blocked_and_never_retried(self):
        self.timbro.rejects_request = True
        move = self._posted_invoice()
        self._drain()
        row = self._row(move)
        self.assertEqual(row.state, "blocked")
        self.assertEqual(row.last_error_code, "validation_failed")
        self.assertIn("Timbro rechazó estos campos (validation_failed): /x", row.last_error_message)
        self.assertNotIn("Invoice request is invalid", row.last_error_message)
        self.assertEqual(move.timbro_operation_status, "blocked")
        attempts = row.attempt_count
        self._drain()
        self.assertEqual(row.attempt_count, attempts)
        self.assertEqual(self.timbro.issued, [])

    def test_rejected_key_holds_invoices_until_the_business_reconnects(self):
        move = self._posted_invoice()
        self.timbro.rejects_key = True
        self._drain()
        row = self._row(move)
        self.assertEqual(self.company.timbro_setup_state, "key_rejected")
        self.assertEqual(row.state, "retry")
        self.assertEqual(row.last_error_code, "connection_not_ready")
        attempts = row.attempt_count

        self._drain()
        self.assertEqual(row.attempt_count, attempts)

        self.timbro.rejects_key = False
        self.company._timbro_connect(BILLING_KEY)
        self.assertEqual(row.state, "pending")
        self._drain()
        self.assertEqual(row.state, "succeeded")
        self.assertEqual(self.timbro.issued, [move.timbro_source_id])
        self.assertEqual(move.timbro_fiscal_number, fiscal_number(1))

    def test_prepared_draft_waits_through_disconnect_and_reuses_its_source_identity(self):
        move = self._draft_invoice()
        prepared_identity = move.timbro_prepared_source_identity
        prepared_database_uuid = move.timbro_prepared_database_uuid
        self.assertTrue(prepared_identity)
        self.assertEqual(prepared_database_uuid, self.company.timbro_database_uuid)

        self.company._timbro_disconnect()
        move.action_post()
        rows = self._row(move)
        self.assertEqual(len(rows), 1)
        row = rows
        self.assertEqual(row.source_id, prepared_identity)
        self.assertEqual(row.source_connection_id, SOURCE_ID)
        self.assertEqual(row.environment, "sandbox")
        self.assertEqual(row.service_origin, "https://stamp.timbro.do")
        self.assertNotIn(":unbound:", row.source_id)
        self.assertEqual(row.attempt_count, 0)

        self._drain()
        row.invalidate_recordset()
        self.assertEqual(row.state, "pending")
        self.assertEqual(self.timbro.issued, [])

        self.company._timbro_connect(BILLING_KEY)
        self.assertEqual(self.company.timbro_source_connection_id, SOURCE_ID)
        self._drain()
        self.assertEqual(self.timbro.issued, [prepared_identity])

        move.invalidate_recordset()
        self.assertEqual(move.timbro_source_id, prepared_identity)
        self.assertEqual(move.timbro_operation_status, "accepted")
        self._drain()
        self.assertEqual(self.timbro.issued, [prepared_identity])

    def test_prepared_draft_cannot_be_sent_through_another_source_connection(self):
        move = self._draft_invoice()
        prepared_identity = move.timbro_prepared_source_identity
        self.company._timbro_disconnect()
        move.action_post()
        row = self._row(move)
        retained_payload = row.payload_json

        self.timbro.source_connection_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        self.company._timbro_connect(BILLING_KEY)
        self._drain()
        self.assertEqual(self.timbro.issued, [])
        self.assertEqual(row.state, "blocked")
        self.assertEqual(row.last_error_code, "source_connection_changed")
        self.assertEqual(row.source_connection_id, SOURCE_ID)
        self.assertEqual(row.source_id, prepared_identity)
        self.assertEqual(row.payload_json, retained_payload)
        self.assertEqual(move.timbro_source_id, prepared_identity)
        self.assertEqual(len(self._row(move)), 1)
        self._drain()
        self.assertEqual(self.timbro.issued, [])

    def test_prepared_identity_is_not_reused_and_does_not_bypass_key_rejection(self):
        move = self._draft_invoice()
        duplicate = move.copy()
        self.assertTrue(move.timbro_prepared_source_identity)
        self.assertTrue(duplicate.timbro_prepared_source_identity)
        self.assertNotEqual(duplicate.timbro_prepared_source_identity, move.timbro_prepared_source_identity)

        self.company._timbro_mark_key_rejected()
        with self.assertRaisesRegex(UserError, "no acepta tu clave de facturación"):
            move.action_post()
        self.assertEqual(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", move.id)]), 0)

    def test_prepared_identity_cannot_post_from_a_copied_database(self):
        move = self._draft_invoice()
        prepared_identity = move.timbro_prepared_source_identity
        database_uuid = self.env["ir.config_parameter"].sudo().search([("key", "=", "database.uuid")], limit=1)
        database_uuid.write({"value": "copied-database-uuid"})
        self.company._timbro_disconnect()

        with self.assertRaisesRegex(UserError, "Conecta Odoo con Timbro"):
            move.action_post()
        self.assertEqual(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", move.id)]), 0)
        self.assertEqual(move.state, "draft")
        self.assertEqual(move.timbro_prepared_source_identity, prepared_identity)
        self.assertNotEqual(move.timbro_prepared_database_uuid, "copied-database-uuid")

    def test_provider_number_becomes_native_invoice_identity_and_survives_replay(self):
        first = self._posted_invoice()
        second = self._posted_invoice()
        self.assertEqual(first.l10n_latam_document_type_id.code, "32")
        for move in (first, second):
            self.assertEqual(move.name, f"* {move.id}")
        self.assertNotEqual(first.name, second.name)
        self.assertEqual(first._l10n_do_get_ncf(), "")
        row = self._row(first)
        original_payload = row.payload_json

        self._drain()
        accepted = first.timbro_fiscal_number
        self.assertRegex(accepted, r"^E32\d{10}$")
        self.assertEqual(first._l10n_do_get_ncf(), accepted)
        self.assertEqual(first.name, accepted)
        self.assertEqual(first.l10n_latam_document_number, accepted)
        row._apply_projection(accepted_projection(1, json.loads(row.payload_json)))
        self.assertEqual(first.name, accepted)
        self.assertEqual(row.payload_json, original_payload)
        self.assertEqual(self._row(first), row)
        html = self.env["ir.actions.report"]._render_qweb_html("account.account_invoices", first.ids)[0]
        self.assertIn(accepted, html.decode())

    def test_fiscal_invoice_name_cannot_be_changed_after_number_assignment(self):
        move = self._posted_invoice()
        self._drain()
        with self.assertRaisesRegex(UserError, "fiscal invoice number cannot be changed"):
            move.write({"name": "E320000000099"})
        self.assertEqual(move.name, move.timbro_fiscal_number)

    def test_existing_posted_name_survives_fiscal_acceptance_and_replay(self):
        move = self._draft_invoice()
        self.assertEqual(move.l10n_latam_document_type_id.code, "32")
        move.write({"name": "INV/00042", "posted_before": True})
        move.action_post()
        self.assertEqual(move.name, "INV/00042")
        accounting_name = move.name
        row = self._row(move)

        self._drain()
        self.assertEqual(move.name, accounting_name)
        self.assertEqual(move._l10n_do_get_ncf(), move.timbro_fiscal_number)
        row._apply_projection(accepted_projection(1, json.loads(row.payload_json)))
        self.assertEqual(move.name, accounting_name)
        self.assertEqual(self._row(move), row)
        self.assertEqual(self.timbro.issued, [move.timbro_source_id])

    def test_secured_journal_keeps_its_native_hash_and_accounting_name(self):
        self.journal.restrict_mode_hash_table = True
        move = self._posted_invoice()
        accounting_name = move.name
        original_hash = move.inalterable_hash
        self.assertTrue(original_hash)

        self._drain()
        self.assertEqual(move.name, accounting_name)
        self.assertEqual(move.inalterable_hash, original_hash)
        self.assertEqual(move._l10n_do_get_ncf(), move.timbro_fiscal_number)
        self.assertTrue(move.timbro_fiscal_number)

    def test_manual_securing_while_pending_does_not_block_fiscal_acceptance(self):
        move = self._posted_invoice()
        accounting_name = move.name
        move._hash_moves(force_hash=True)
        original_hash = move.inalterable_hash
        self.assertTrue(original_hash)
        self.assertFalse(move.restrict_mode_hash_table)

        self._drain()
        self.assertEqual(move.name, accounting_name)
        self.assertEqual(move.inalterable_hash, original_hash)
        self.assertTrue(move.timbro_fiscal_number)
        self.assertEqual(move._l10n_do_get_ncf(), move.timbro_fiscal_number)

    def test_period_lock_while_pending_does_not_block_fiscal_acceptance(self):
        move = self._posted_invoice()
        accounting_name = move.name
        self.company.fiscalyear_lock_date = move.date
        self.assertTrue(move._get_violated_lock_dates(move.date, has_tax=True))

        self._drain()
        self.assertEqual(move.name, accounting_name)
        self.assertTrue(move.timbro_fiscal_number)
        self.assertEqual(move._l10n_do_get_ncf(), move.timbro_fiscal_number)

    def test_another_einvoice_module_stops_posting_and_sending(self):
        move = self._posted_invoice()
        self.env["ir.module.module"].create(
            {
                "name": "l10n_do_edi",
                "shortdesc": "Facturación electrónica DO",
                "state": "installed",
            }
        )
        self.company.invalidate_recordset(["timbro_conflict_message"])
        self.assertIn("otro módulo de facturación electrónica", self.company._timbro_sending_blocker())
        with self.assertRaisesRegex(UserError, "otro módulo de facturación electrónica"):
            self._posted_invoice()
        self._drain()
        self.assertEqual(self._row(move).state, "pending")
        self.assertEqual(self.timbro.issued, [])

    def _wire(self, move):
        request = json.loads(self._row(move).payload_json)
        return request if request.get("type") in {"E31", "E32", "E41"} else request["document"]["snapshot"]

    def _sale(self, lines):
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": self.company.timbro_final_consumer_partner_id.id,
                "invoice_line_ids": [
                    (0, 0, {"name": name, "quantity": 1, "price_unit": price, "tax_ids": [(6, 0, taxes.ids)]})
                    for name, price, taxes in lines
                ],
            }
        )

    def _service_bill(self, taxes, prices=(1000,)):
        supplier = self.env["res.partner"].create(
            {
                "name": "Juan Plomero",
                "vat": "00114272360",
                "ref": "VENDOR-41",
            }
        )
        service = self.env["product.product"].create({"name": "Plomería", "type": "service"})
        return self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": self.env["account.journal"]
                .search(
                    [
                        ("company_id", "=", self.company.id),
                        ("type", "=", "purchase"),
                    ],
                    limit=1,
                )
                .id,
                "invoice_date": fields.Date.today(),
                "partner_id": supplier.id,
                "timbro_payment_type": "1",
                "l10n_latam_document_number": "PROV-001",
                "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code("41").id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": service.id,
                            "name": "Plomería",
                            "quantity": 1,
                            "price_unit": price,
                            "tax_ids": [(6, 0, taxes.ids)],
                        },
                    )
                    for price in prices
                ],
            }
        )

    def test_taxable_sale_sends_net_prices_whose_itbis_matches_odoo(self):
        move = self._sale([("Queso", 45.99, self.tax), ("Pan", 8.75, self.tax)])
        move.action_post()
        wire = self._wire(move)
        self.assertEqual([item["unitPrice"] for item in wire["items"]], ["45.9900", "8.7500"])
        self.assertTrue(all(item["tax"] == {"kind": "itbis_18", "included": False} for item in wire["items"]))
        self.assertEqual(wire["expectedTotals"]["tax"], "9.85")
        self.assertAlmostEqual(move.amount_tax, 9.85, places=2)
        self.assertAlmostEqual(move.amount_total, 64.59, places=2)

    def test_price_included_sale_is_sent_tax_inclusive_at_odoos_totals(self):
        included = self.tax.copy({"name": "18% ITBIS incluido", "price_include_override": "tax_included"})
        for prices, tax, total in (((25, 25), 7.63, 50), ((10, 10, 10), 4.58, 30), ((118,), 18, 118)):
            with self.subTest(prices=prices):
                move = self._sale([("Almuerzo", price, included) for price in prices])
                move.action_post()
                self.assertAlmostEqual(move.amount_tax, tax, places=2)
                self.assertAlmostEqual(move.amount_total, total, places=2)
                wire = self._wire(move)
                self.assertEqual([item["unitPrice"] for item in wire["items"]], [f"{price:.4f}" for price in prices])
                self.assertTrue(all(item["tax"]["included"] for item in wire["items"]))
                self.assertEqual(wire["expectedTotals"]["total"], f"{total:.2f}")

    def test_price_included_hundred_is_posted_and_sent_at_odoos_totals(self):
        included = self.tax.copy({"name": "18% ITBIS incluido", "price_include_override": "tax_included"})
        move = self._sale([("Almuerzo", 100, included)])
        move.action_post()
        self.assertAlmostEqual(move.amount_untaxed, 84.75, places=2)
        self.assertAlmostEqual(move.amount_tax, 15.25, places=2)
        self.assertAlmostEqual(move.amount_total, 100, places=2)
        wire = self._wire(move)
        self.assertEqual(wire["items"][0]["unitPrice"], "100.0000")
        self.assertTrue(wire["items"][0]["tax"]["included"])
        self.assertEqual(
            wire["expectedTotals"], {"net": "84.75", "tax": "15.25", "total": "100.00", "nonBillable": "0.00"}
        )

    def test_line_discount_is_sent_as_the_exact_discounted_unit_price(self):
        move = self._sale([("Queso", 45.99, self.tax)])
        move.invoice_line_ids.discount = 10
        move.action_post()
        wire = self._wire(move)
        self.assertEqual(wire["items"][0]["unitPrice"], "41.3910")
        self.assertEqual(
            wire["expectedTotals"], {"net": "41.39", "tax": "7.45", "total": "48.84", "nonBillable": "0.00"}
        )
        self.assertAlmostEqual(move.amount_total, 48.84, places=2)

    def test_discount_that_needs_more_than_four_decimals_is_refused_before_posting(self):
        move = self._sale([("Queso", 99.99, self.tax)])
        move.invoice_line_ids.discount = 12.5
        with self.assertRaisesRegex(UserError, "cuatro decimales"):
            move.action_post()
        self.assertEqual(move.state, "draft")

    def test_a_company_that_rounds_per_line_is_told_how_timbro_rounds(self):
        self.company.tax_calculation_rounding_method = "round_per_line"
        included = self.tax.copy({"name": "18% ITBIS incluido", "price_include_override": "tax_included"})
        move = self._sale([("Almuerzo", 25, included), ("Cena", 25, included)])
        with self.assertRaisesRegex(UserError, "Redondeo por impuesto"):
            move.action_post()
        self.assertEqual(move.state, "draft")
        self.company.tax_calculation_rounding_method = "round_globally"
        move = self._sale([("Almuerzo", 25, included), ("Cena", 25, included)])
        move.action_post()
        self.assertAlmostEqual(move.amount_tax, 7.63, places=2)

    def test_mixed_price_included_and_excluded_itbis_sends_net_prices(self):
        included = self.tax.copy({"name": "18% ITBIS incluido", "price_include_override": "tax_included"})
        move = self._sale([("Almuerzo", 118, included), ("Café", 50, self.tax)])
        move.action_post()
        wire = self._wire(move)
        self.assertEqual([item["unitPrice"] for item in wire["items"]], ["118.0000", "50.0000"])
        self.assertEqual([item["tax"]["included"] for item in wire["items"]], [True, False])

    def test_e41_posts_with_the_chart_withholding_taxes(self):
        company = self.company
        taxable = self.env["account.tax"].create(
            {
                "name": "E41 test ITBIS 18%",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": company.id,
                "l10n_do_fiscal_tax_treatment": "itbis_18",
            }
        )
        withheld_itbis = self.env["account.tax"].create(
            {
                "name": "E41 test 100% ITBIS withholding",
                "amount": -18,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": company.id,
                "timbro_withholding": "itbis",
            }
        )
        withheld_income_tax = self.env["account.tax"].create(
            {
                "name": "E41 test 10% income withholding",
                "amount": -10,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": company.id,
                "timbro_withholding": "income_tax",
            }
        )
        move = self._service_bill(taxable | withheld_itbis | withheld_income_tax)
        self.assertAlmostEqual(move.amount_total, 900, places=2)
        move.action_post()
        wire = self._wire(move)
        self.assertEqual(wire["items"][0]["unitPrice"], "1000.0000")
        self.assertEqual(wire["items"][0]["tax"]["kind"], "itbis_18")
        self.assertEqual(
            wire["items"][0]["withholding"],
            {"itbisAmount": "180.00", "incomeTaxAmount": "100.00"},
        )
        self.assertEqual(wire["supplier"]["internalCode"], "VENDOR-41")
        self.assertNotIn("contactName", wire["supplier"])
        self.assertNotIn("email", wire["supplier"])
        self.assertNotIn("address", wire["supplier"])
        self.assertNotIn("municipalityCode", wire["supplier"])
        self.assertNotIn("provinceCode", wire["supplier"])

    def test_e33_and_e34_post_through_canonical_invoice_contract(self):
        partner = self.env["res.partner"].create({"name": "Cliente de notas", "vat": "101010101"})
        original = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": partner.id,
                "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code("31").id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": "Servicio original",
                            "quantity": 1,
                            "price_unit": 100,
                            "tax_ids": [(6, 0, self.tax.ids)],
                        },
                    )
                ],
            }
        )
        original.action_post()
        self._drain()
        self.assertEqual(original.timbro_operation_status, "accepted")

        debit = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": partner.id,
                "debit_origin_id": original.id,
                "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code("33").id,
                "timbro_adjustment_correction": "correct_amounts",
                "timbro_adjustment_reason": "Corrección de monto",
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": "Ajuste adicional",
                            "quantity": 1,
                            "price_unit": 10,
                            "tax_ids": [(6, 0, self.tax.ids)],
                        },
                    )
                ],
            }
        )
        debit.action_post()
        debit_payload = json.loads(self._row(debit).ensure_one().payload_json)
        self.assertEqual(debit_payload["type"], "E33")
        self.assertEqual(debit_payload["originalInvoiceId"], original.timbro_operation_id)
        self.assertEqual(debit_payload["modificationCode"], "3")
        self.assertNotIn("buyer", debit_payload)
        self._drain()
        self.assertEqual(debit.timbro_operation_status, "accepted")

        credit = self.env["account.move"].create(
            {
                "move_type": "out_refund",
                "journal_id": self.journal.id,
                "partner_id": partner.id,
                "reversed_entry_id": original.id,
                "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code("34").id,
                "timbro_adjustment_correction": "correct_amounts",
                "timbro_adjustment_reason": "Corrección parcial de monto",
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": "Reembolso parcial",
                            "quantity": 1,
                            "price_unit": 50,
                            "tax_ids": [(6, 0, self.tax.ids)],
                        },
                    )
                ],
            }
        )
        credit.action_post()
        credit_payload = json.loads(self._row(credit).ensure_one().payload_json)
        self.assertEqual(credit_payload["type"], "E34")
        self.assertEqual(credit_payload["originalInvoiceId"], original.timbro_operation_id)
        self.assertEqual(credit_payload["modificationCode"], "3")
        self.assertNotIn("buyer", credit_payload)
        self.assertNotIn("allocations", credit_payload["paymentTerms"])
        self._drain()
        self.assertEqual(credit.timbro_operation_status, "accepted")

    def test_e41_without_the_itbis_withholding_is_refused(self):
        move = self._service_bill(self.chart.ref("tax_18_purch"))
        with self.assertRaisesRegex(UserError, "100 % del ITBIS facturado"):
            with self.cr.savepoint():
                move.action_post()
        move.invalidate_recordset(["state"])
        self.assertEqual(move.state, "draft")

    def test_e41_with_cent_prices_posts_with_withholding_allocated_across_lines(self):
        group = self.chart.ref("tax_group_person_services_15")
        for prices in ((1000.09,), (1000.32,), (10.03, 10.03), (10.03, 20.07, 33.33, 7.77, 1.01)):
            with self.subTest(prices=prices):
                move = self._service_bill(group, prices)
                move.action_post()
                withheld = move._timbro_withheld_totals()
                wire = self._wire(move)
                self.assertEqual(
                    sum(Decimal(line["withholding"]["itbisAmount"]) for line in wire["items"]),
                    Decimal(str(withheld["itbis"])).quantize(Decimal("0.01")),
                )
                self.assertEqual(
                    sum(Decimal(line["withholding"]["incomeTaxAmount"]) for line in wire["items"]),
                    Decimal(str(withheld["income_tax"])).quantize(Decimal("0.01")),
                )
                if prices == (10.03, 10.03):
                    self.assertEqual(
                        [line["withholding"] for line in wire["items"]],
                        [
                            {"itbisAmount": "1.81", "incomeTaxAmount": "1.51"},
                            {"itbisAmount": "1.80", "incomeTaxAmount": "1.50"},
                        ],
                    )

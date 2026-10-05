"""Community Odoo 20 install/integration coverage."""

import base64
import json
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import BinaryBytes
from psycopg2 import IntegrityError
from timbro_invoices import testing

from ..models.client import TimbroRefusal
from ..models.mapping import MappingError, build_issue_request
from ..models.outbox import LeaseLost
from ..models.readiness_projection import DOCUMENT_TYPES
from .common import connect_timbro

_PNG_PIXEL = BinaryBytes(
    base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=")
)


@tagged("post_install", "-at_install")
class OdooIntegrationTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("es_ES")
        cls.env["ir.module.module"].search(
            [
                ("name", "=", "l10n_do_timbro"),
            ]
        )._update_translations(filter_lang="es_ES")
        cls.company = cls.env.company
        cls.company.vat = "131793916"
        connect_timbro(cls.company, timbro_fiscal_readiness_state="ready")
        cls.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(
            l10n_do_timbro_readiness_internal=True
        ).create([{"company_id": cls.company.id, "document_type": code, "status": "ready"} for code in DOCUMENT_TYPES])
        cls.dop = cls.env.ref("base.DOP")
        cls.dop.active = True
        cls.journal = cls.env["account.journal"].search(
            [("type", "=", "sale"), ("company_id", "=", cls.company.id)], limit=1
        )
        cls.income = cls.env["account.account"].search(
            [("account_type", "=", "income"), ("company_ids", "in", cls.company.ids)], limit=1
        )
        cls.tax = cls.env["account.tax"].create(
            {
                "name": "Timbro ITBIS 18",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include": False,
                "company_id": cls.company.id,
                "l10n_do_fiscal_tax_treatment": "itbis_18",
            }
        )
        cls.account_user = (
            cls.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Timbro invoice user",
                    "login": "timbro-invoice-user",
                    "company_id": cls.company.id,
                    "company_ids": [Command.set(cls.company.ids)],
                    "group_ids": [
                        Command.set(
                            [
                                cls.env.ref("account.group_account_user").id,
                                cls.env.ref("account.group_account_manager").id,
                            ]
                        )
                    ],
                }
            )
        )

    def _invoice(self, document_type="32", move_type="out_invoice", partner=None, **extra):
        values = {
            "move_type": move_type,
            "company_id": self.company.id,
            "currency_id": self.dop.id,
            "journal_id": self.journal.id,
            "partner_id": (partner or self.env["res.partner"].create({"name": "Consumer E32"})).id,
            "invoice_line_ids": [
                (
                    0,
                    0,
                    {
                        "name": "Coffee",
                        "account_id": self.income.id,
                        "quantity": 1,
                        "price_unit": 100,
                        "discount": 10,
                        "tax_ids": [(6, 0, self.tax.ids)],
                    },
                )
            ],
            "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code(document_type).id,
        }
        values.update(extra)
        return self.env["account.move"].create(values)

    def _fiscal_attachments(self, origin):
        return self.env["ir.attachment"].search(
            [
                ("res_model", "=", origin._name),
                ("res_id", "=", origin.id),
                ("company_id", "=", origin.company_id.id),
                ("timbro_invoice_id", "!=", False),
            ]
        )

    def _sale_wire(self, move):
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        request = json.loads(row.payload_json)
        return request

    def _purchase_invoice(self, document_type, partner, line_values, **extra):
        values = {
            "move_type": "in_invoice",
            "invoice_date": fields.Date.today(),
            "company_id": self.company.id,
            "currency_id": self.dop.id,
            "timbro_payment_type": "1",
            "journal_id": self.env["account.journal"]
            .search(
                [
                    ("type", "=", "purchase"),
                    ("company_id", "=", self.company.id),
                ],
                limit=1,
            )
            .id,
            "partner_id": partner.id,
            "invoice_line_ids": [(0, 0, line_values)],
            "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code(document_type).id,
        }
        values.update(extra)
        return self.env["account.move"].create(values)

    def test_install_reuses_core_document_types_core_groups_and_company_rule(self):
        DocumentType = self.env["l10n_latam.document.type"]
        for code in ("31", "32", "33", "34"):
            self.assertEqual(DocumentType._timbro_for_code(code), self.env.ref(f"l10n_do.ecf_{code}"))
        self.assertEqual(DocumentType._timbro_for_code("47").code, "47")
        self.assertEqual(
            self.env.ref("l10n_do_timbro.menu_timbro_outbox").group_ids,
            self.env.ref("base.group_no_one"),
        )
        self.assertIn("company_ids", self.env.ref("l10n_do_timbro.rule_timbro_outbox_company").domain)

    def test_explicit_foreign_identity_does_not_require_a_guessed_country(self):
        partner = self.env["res.partner"].create(
            {
                "name": "Visitor Example",
                "vat": "PASSPORT-42",
                "timbro_fiscal_identity_kind": "foreign",
            }
        )
        move = self._invoice(partner=partner)
        self.assertEqual(
            move._timbro_buyer_snapshot(partner),
            {
                "identity_kind": "foreign",
                "foreign_identifier": "PASSPORT-42",
                "legal_name": "Visitor Example",
            },
        )

    def test_posting_requires_current_fiscal_readiness_for_connected_company(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_connection_state": "not_connected",
                "timbro_fiscal_readiness_state": "not_ready",
            }
        )
        disconnected = self._invoice()
        with self.assertRaisesRegex(UserError, "Conecta Odoo con Timbro"):
            disconnected.action_post()
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_connection_state": "connected",
                "timbro_fiscal_readiness_state": "not_ready",
                "timbro_readiness_message": "Completa la configuración del certificado y la numeración en Timbro",
                "timbro_numbering_mode": "external",
            }
        )
        move = self._invoice(timbro_external_fiscal_number="E320000000001")
        with patch.object(type(self.company), "_timbro_refresh_readiness", return_value=False) as refresh:
            with self.assertRaisesRegex(UserError, "Completa la configuración del certificado"):
                move.action_post()
            refresh.assert_called_once()
            self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
                {
                    "timbro_fiscal_readiness_state": "ready",
                }
            )
            move.action_post()
        self.assertEqual(move.state, "posted")

    def test_post_maps_discounted_net_line_and_recovers_same_source_coordinate(self):
        move = self._invoice()
        move.l10n_do_fiscal_income_type = "02"
        self.company.l10n_do_fiscal_default_income_type = "04"
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])
        self.assertEqual(len(row), 1)
        payload = __import__("json").loads(row.payload_json)
        self.assertEqual(payload["incomeType"], "02")
        self.assertEqual(payload["items"][0]["unitPrice"], "90.0000")
        self.assertFalse(payload["items"][0]["tax"]["included"])
        self.assertEqual(payload["source"]["id"], move.timbro_source_id)
        self.assertEqual(payload["source"]["version"], move.timbro_source_version)
        self.assertEqual(payload["invoiceReference"], move.timbro_source_id)
        move._timbro_enqueue_issue()
        self.assertEqual(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", move.id)]), 1)

    def test_small_amount_rounding_follows_round_globally_and_explains_round_per_line(self):
        for method, expected_tax in [("round_globally", 0.53), ("round_per_line", 0.54)]:
            with self.subTest(rounding=method):
                self.company.tax_calculation_rounding_method = method
                move = self._invoice(
                    invoice_date=fields.Date.today(),
                    invoice_line_ids=[
                        Command.create(
                            {
                                "name": f"Small sale {index}",
                                "account_id": self.income.id,
                                "quantity": 1,
                                "price_unit": 0.99,
                                "tax_ids": [Command.set(self.tax.ids)],
                            }
                        )
                        for index in range(3)
                    ],
                )
                self.assertAlmostEqual(move.amount_untaxed, 2.97, places=2)
                self.assertAlmostEqual(move.amount_tax, expected_tax, places=2)
                if method == "round_globally":
                    request = move._timbro_issue_request()
                    self.assertEqual(len(request["items"]), 3)
                    self.assertEqual(request["expectedTotals"]["tax"], "0.53")
                else:
                    with self.assertRaisesRegex(MappingError, "impuestos de 0.53 y un total de 3.50") as raised:
                        move._timbro_issue_request()
                    self.assertIn("Redondeo por impuesto", raised.exception.action)
                    held = move._timbro_issue_request(reconcile_totals=False)
                    self.assertEqual(held["expectedTotals"]["tax"], "0.54")

    def test_default_code_is_sent_as_an_internal_item_code(self):
        partner = self.env["res.partner"].create({"name": "E31 buyer", "vat": "101010101"})
        product = self.env["product.product"].create(
            {
                "name": "Catalog product",
                "default_code": "SELLER-SKU-01",
                "taxes_id": [Command.set(self.tax.ids)],
            }
        )
        move = self._invoice(document_type="31", partner=partner)
        move.invoice_line_ids.write({"product_id": product.id})
        request = move._timbro_issue_request()
        self.assertEqual(request["items"][0]["itemCodes"], [{"typeCode": "Interna", "code": "SELLER-SKU-01"}])

    def test_overlength_product_default_code_refuses_issue_before_admission(self):
        partner = self.env["res.partner"].create({"name": "E31 buyer", "vat": "101010101"})
        product = self.env["product.product"].create(
            {"name": "Long code", "default_code": "S" * 36, "taxes_id": [Command.set(self.tax.ids)]}
        )
        move = self._invoice(document_type="31", partner=partner)
        move.invoice_line_ids.write({"product_id": product.id})
        with self.assertRaisesRegex(UserError, "referencia del producto no se puede usar"):
            move.with_context(lang="es_ES").action_post()
        self.assertFalse(self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)]))

    def test_xml_invalid_product_reference_refuses_issue_before_admission(self):
        partner = self.env["res.partner"].create({"name": "E31 buyer", "vat": "101010101"})
        product = self.env["product.product"].create(
            {"name": "Invalid code", "default_code": "SKU\u000b42", "taxes_id": [Command.set(self.tax.ids)]}
        )
        move = self._invoice(document_type="31", partner=partner)
        move.invoice_line_ids.write({"product_id": product.id})
        with self.assertRaisesRegex(UserError, "product reference cannot be used"):
            move.action_post()
        self.assertFalse(self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)]))

    def test_changed_admitted_invoice_never_creates_another_source_version(self):
        move = self._invoice()
        move.action_post()
        Outbox = self.env["l10n_do_timbro.outbox"]
        row = Outbox.search([("move_id", "=", move.id)])
        retained_payload = row.payload_json
        changed_request = deepcopy(json.loads(retained_payload))
        changed_request["items"][0]["unitPrice"] = "91.0000"
        for state in ("pending", "processing", "retry", "blocked", "succeeded"):
            with self.subTest(state=state):
                row.sudo().with_context(timbro_internal_outbox=True).write({"state": state})
                with self.assertRaisesRegex(UserError, "saved fiscal version"):
                    Outbox._create_from_move(move, changed_request)
                self.assertEqual(row.payload_json, retained_payload)
                self.assertEqual(row.source_version, "v1")
                self.assertEqual(Outbox.search_count([("move_id", "=", move.id)]), 1)

    def test_another_invoice_cannot_reuse_an_admitted_source(self):
        move = self._invoice()
        move.action_post()
        Outbox = self.env["l10n_do_timbro.outbox"]
        row = Outbox.search([("move_id", "=", move.id)])
        other_move = self._invoice()
        with self.assertRaisesRegex(UserError, "saved fiscal version"):
            Outbox._create_from_move(other_move, json.loads(row.payload_json))
        self.assertEqual(row.move_id, move)
        self.assertFalse(Outbox.search([("move_id", "=", other_move.id)]))

    def test_admitted_invoice_content_is_immutable_for_internal_workers(self):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])
        worker_row = row.sudo().with_context(timbro_internal_outbox=True)
        for values in (
            {"payload_json": "{}"},
            {"source_version": "v2"},
            {"move_id": False},
            {"source_connection_id": "other"},
            {"environment": "production"},
            {"service_origin": "https://other.test"},
        ):
            with self.subTest(values=values):
                with self.assertRaises(AccessError):
                    worker_row.write(values)
                with self.assertRaises(AccessError):
                    worker_row._fenced_write("worker", values)
        with self.assertRaises(AccessError):
            worker_row.unlink()
        worker_row.write({"state": "retry", "attempt_count": 1})
        self.assertEqual(row.state, "retry")
        self.assertEqual(row.attempt_count, 1)
        self.assertEqual(row.source_version, "v1")

    def test_outbox_retains_namespace_and_refuses_connection_rebind(self):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])
        self.assertEqual(row.source_connection_id, self.company.timbro_source_connection_id)
        self.assertEqual(row.environment, "sandbox")
        self.assertEqual(row.service_origin, "https://stamp.timbro.do")
        company = self.company.sudo().with_context(l10n_do_timbro_connection_internal=True)
        namespace = {
            "timbro_source_connection_id": company.timbro_source_connection_id,
            "timbro_environment": company.timbro_environment,
        }
        for values in (
            {"timbro_source_connection_id": "44444444-4444-4444-8444-444444444444"},
            {"timbro_environment": "certification"},
        ):
            with self.subTest(values=values):
                company.write(values)
                with self.assertRaises(TimbroRefusal) as raised:
                    row._client()
                self.assertEqual(raised.exception.code, "source_connection_changed")
                company.write(namespace)
        with patch("odoo.addons.l10n_do_timbro.models.outbox.timbro_origin", return_value="https://other.test"):
            with self.assertRaises(TimbroRefusal) as raised:
                row._client()
            self.assertEqual(raised.exception.code, "source_connection_changed")
        with patch.object(type(self.company), "_timbro_client") as client:
            self.assertIs(row._client(), client.return_value)
            client.assert_called_once()
        self.assertEqual(row.source_connection_id, namespace["timbro_source_connection_id"])

    def test_explicit_foreign_fiscal_identity_survives_missing_country(self):
        partner = self.env["res.partner"].create(
            {
                "name": "Checkout foreign buyer",
                "vat": "FOREIGN-123",
                "timbro_fiscal_identity_kind": "foreign",
            }
        )
        move = self._invoice(partner=partner)
        buyer = move._timbro_buyer_snapshot(partner)
        self.assertEqual(buyer["identity_kind"], "foreign")
        self.assertEqual(buyer["foreign_identifier"], "FOREIGN-123")

    def test_purchase_e41_goods_include_zero_itbis_withholding_when_exempt(self):
        exempt_tax = self.env["account.tax"].create(
            {
                "name": "Timbro E41 purchase exempt",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "exempt",
            }
        )
        supplier = self.env["res.partner"].create(
            {
                "name": "E41 supplier",
                "vat": "131880681",
                "ref": "VENDOR-41",
            }
        )
        expense = self.env["account.account"].search(
            [
                ("account_type", "=", "expense"),
                ("company_ids", "in", self.company.ids),
            ],
            limit=1,
        )
        move = self._purchase_invoice(
            "41",
            supplier,
            {
                "name": "Goods without ISR withholding",
                "account_id": expense.id,
                "quantity": 1,
                "price_unit": 100,
                "tax_ids": [(6, 0, exempt_tax.ids)],
            },
        )
        move.action_post()

        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        payload = __import__("json").loads(row.payload_json)
        line = payload["items"][0]
        self.assertEqual(line["kind"], "good")
        self.assertEqual(line["withholding"], {"itbisAmount": "0.00"})
        for optional_field in ("contactName", "email", "address", "municipalityCode", "provinceCode"):
            self.assertNotIn(optional_field, payload["supplier"])
        self.assertEqual(payload["supplier"]["internalCode"], "VENDOR-41")
        supplier_snapshot = move._timbro_purchase_snapshot()["supplier"]
        self.assertNotIn("contact_name", supplier_snapshot)
        self.assertFalse(supplier_snapshot["email"])
        self.assertFalse(supplier_snapshot["address"])
        self.assertFalse(supplier_snapshot["municipality_code"])
        self.assertFalse(supplier_snapshot["province_code"])
        self.assertEqual(supplier_snapshot["internal_code"], "VENDOR-41")

    def test_purchase_e41_withholds_all_itbis_through_a_withholding_tax(self):
        taxable_tax = self.env["account.tax"].create(
            {
                "name": "Timbro E41 purchase ITBIS 18",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "itbis_18",
            }
        )
        withholding_tax = self.env["account.tax"].create(
            {
                "name": "Timbro E41 retención 100 % ITBIS",
                "amount": -18,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": self.company.id,
                "timbro_withholding": "itbis",
            }
        )
        supplier = self.env["res.partner"].create(
            {
                "name": "E41 informal supplier",
                "vat": "131880681",
                "email": "supplier@example.com",
                "street": "Santo Domingo",
                "timbro_municipality_code": "010100",
                "timbro_province_code": "010000",
            }
        )
        expense = self.env["account.account"].search(
            [
                ("account_type", "=", "expense"),
                ("company_ids", "in", self.company.ids),
            ],
            limit=1,
        )
        move = self._purchase_invoice(
            "41",
            supplier,
            {
                "name": "Taxable goods from informal supplier",
                "account_id": expense.id,
                "quantity": 1,
                "price_unit": 100,
                "tax_ids": [(6, 0, (taxable_tax | withholding_tax).ids)],
            },
        )
        move.action_post()

        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        line = __import__("json").loads(row.payload_json)["items"][0]
        self.assertEqual(line["kind"], "good")
        self.assertEqual(line["unitPrice"], "100.0000")
        self.assertEqual(line["tax"]["kind"], "itbis_18")
        self.assertFalse(line["tax"].get("included", False))
        self.assertEqual(line["withholding"], {"itbisAmount": "18.00"})
        self.assertAlmostEqual(move.amount_untaxed, 100, places=2)
        self.assertAlmostEqual(move.amount_tax, 0, places=2)
        self.assertAlmostEqual(move.amount_total, 100, places=2)

        without_withholding = self._purchase_invoice(
            "41",
            supplier,
            {
                "name": "Taxable goods without the ITBIS withholding",
                "account_id": expense.id,
                "quantity": 1,
                "price_unit": 100,
                "tax_ids": [(6, 0, taxable_tax.ids)],
            },
        )
        with self.assertRaises(MappingError) as raised:
            without_withholding._timbro_purchase_snapshot()
        self.assertEqual(raised.exception.code, "purchase_itbis_withholding_mismatch")

    def test_purchase_e41_validates_optional_supplier_location_codes_before_queue(self):
        exempt_tax = self.env["account.tax"].create(
            {
                "name": "Timbro E41 location test exempt",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "exempt",
            }
        )
        expense = self.env["account.account"].search(
            [
                ("account_type", "=", "expense"),
                ("company_ids", "in", self.company.ids),
            ],
            limit=1,
        )
        invalid_locations = (
            ({"timbro_municipality_code": "0101A0"}, "debe tener seis dígitos"),
            ({"timbro_municipality_code": "020100", "timbro_province_code": "010000"}, "no corresponden entre sí"),
        )
        Outbox = self.env["l10n_do_timbro.outbox"]
        for index, (location, error_message) in enumerate(invalid_locations):
            supplier = self.env["res.partner"].create(
                {
                    "name": f"E41 supplier without valid location {index}",
                    "vat": "131880681",
                    "email": "supplier@example.com",
                    "street": "Santo Domingo",
                    **location,
                }
            )
            move = self._purchase_invoice(
                "41",
                supplier,
                {
                    "name": "Exempt purchase before invalid location check",
                    "account_id": expense.id,
                    "quantity": 1,
                    "price_unit": 100,
                    "tax_ids": [(6, 0, exempt_tax.ids)],
                },
            )
            with self.assertRaisesRegex(UserError, error_message):
                with self.cr.savepoint():
                    move.action_post()
            move.invalidate_recordset(["state"])
            self.assertEqual(move.state, "draft")
            self.assertFalse(Outbox.search_count([("move_id", "=", move.id)]))

    def _isr_remittance_tax(self):
        return self.env["account.tax"].create(
            {
                "name": "Timbro E47 retención ISR 27 %",
                "amount": -27,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": self.company.id,
                "timbro_withholding": "income_tax",
            }
        )

    def test_purchase_e47_requires_a_service_product_for_positive_isr(self):
        exempt_tax = self.env["account.tax"].create(
            {
                "name": "Timbro E47 purchase exempt",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "exempt",
            }
        )
        isr_tax = self._isr_remittance_tax()
        payee = self.env["res.partner"].create({"name": "Foreign service payee", "vat": "US-PAYEE-47"})
        expense = self.env["account.account"].search(
            [
                ("account_type", "=", "expense"),
                ("company_ids", "in", self.company.ids),
            ],
            limit=1,
        )
        free_text = self._purchase_invoice(
            "47",
            payee,
            {
                "name": "Servicio exterior sin producto",
                "account_id": expense.id,
                "quantity": 1,
                "price_unit": 1000,
                "tax_ids": [(6, 0, (exempt_tax | isr_tax).ids)],
            },
            timbro_withholding_authority_reference="AUTH-ISR-47",
        )
        with self.assertRaisesRegex(UserError, "producto de servicio"):
            free_text.action_post()
        self.assertEqual(
            self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", free_text.id)]),
            0,
        )

        service_product = self.env["product.product"].create(
            {
                "name": "Foreign professional service",
                "type": "service",
            }
        )
        service = self._purchase_invoice(
            "47",
            payee,
            {
                "name": "Foreign professional service",
                "product_id": service_product.id,
                "account_id": expense.id,
                "quantity": 1,
                "price_unit": 1000,
                "tax_ids": [(6, 0, (exempt_tax | isr_tax).ids)],
            },
            timbro_withholding_authority_reference="AUTH-ISR-47",
        )
        service.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", service.id)], limit=1)
        self.assertEqual(row.state, "pending")
        self.assertEqual(service.timbro_operation_status, "queued")
        line = __import__("json").loads(row.payload_json)["items"][0]
        self.assertEqual(line["kind"], "service")
        self.assertEqual(line["incomeTaxWithheld"], "270.00")

    def test_purchase_e47_requires_service_even_when_isr_is_zero(self):
        exempt_tax = self.env["account.tax"].create(
            {
                "name": "Timbro E47 zero ISR exempt",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "exempt",
            }
        )
        payee = self.env["res.partner"].create({"name": "Foreign payee, zero ISR", "vat": "US-PAYEE-47-ZERO"})
        expense = self.env["account.account"].search(
            [
                ("account_type", "=", "expense"),
                ("company_ids", "in", self.company.ids),
            ],
            limit=1,
        )
        goods = self._purchase_invoice(
            "47",
            payee,
            {
                "name": "Foreign goods without ISR",
                "account_id": expense.id,
                "quantity": 1,
                "price_unit": 100,
                "tax_ids": [(6, 0, exempt_tax.ids)],
            },
            timbro_withholding_authority_reference="AUTH-ISR-47",
        )
        with self.assertRaisesRegex(UserError, "producto de servicio"):
            with self.cr.savepoint():
                goods.action_post()
        goods.invalidate_recordset(["state"])
        self.assertEqual(goods.state, "draft")
        self.assertFalse(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", goods.id)]))

    def test_purchase_e43_and_e47_emit_canonical_invoice_requests(self):
        # The generic test company can use the database's default currency.
        # E47 foreign-source amounts require a DOP company currency so Odoo's
        # source-to-company conversion is the same fact the canonical request carries.
        self.company.write({"currency_id": self.dop.id})
        self.assertEqual(self.company.currency_id, self.dop)
        exempt_tax = self.env["account.tax"].create(
            {
                "name": "Timbro minor expense exempt",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "exempt",
            }
        )
        expense = self.env["account.account"].search(
            [
                ("account_type", "=", "expense"),
                ("company_ids", "in", self.company.ids),
            ],
            limit=1,
        )
        employee = self.env["res.partner"].create({"name": "Employee minor expense"})
        minor_expense = self._purchase_invoice(
            "43",
            employee,
            {
                "name": "Parking expense",
                "account_id": expense.id,
                "quantity": 2,
                "price_unit": 150,
                "tax_ids": [(6, 0, exempt_tax.ids)],
            },
            timbro_payment_type=False,
        )
        minor_expense.action_post()
        minor_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", minor_expense.id)], limit=1)
        minor_request = json.loads(minor_row.payload_json)
        self.assertEqual(minor_request["type"], "E43")
        self.assertNotIn("paymentTerms", minor_request)
        self.assertEqual(minor_request["items"][0]["kind"], "good")
        self.assertEqual(minor_request["items"][0]["unitPrice"], "150.0000")
        self.assertEqual(
            minor_request["expectedTotals"], {"net": "300.00", "tax": "0.00", "total": "300.00", "nonBillable": "0.00"}
        )

        usd = self.env.ref("base.USD")
        usd.active = True
        today = fields.Date.today()
        rates = self.env["res.currency.rate"]
        rate = rates.search(
            [
                ("currency_id", "=", usd.id),
                ("company_id", "=", self.company.id),
                ("name", "=", today),
            ],
            limit=1,
        )
        if rate:
            rate.write({"rate": 0.5})
        else:
            rates.create(
                {
                    "name": today,
                    "rate": 0.5,
                    "currency_id": usd.id,
                    "company_id": self.company.id,
                }
            )
        exchange_rate = usd._get_conversion_rate(usd, self.dop, self.company, today)
        self.assertNotEqual(exchange_rate, 1.0)
        withholding_tax = self._isr_remittance_tax()
        foreign_payee = self.env["res.partner"].create({"name": "Foreign service payee", "vat": "US-PAYEE-47"})
        service_product = self.env["product.product"].create(
            {"name": "Foreign professional service", "type": "service"}
        )
        foreign_payment = self._purchase_invoice(
            "47",
            foreign_payee,
            {
                "name": "Foreign professional service",
                "product_id": service_product.id,
                "account_id": expense.id,
                "quantity": 1,
                "price_unit": 1000,
                "tax_ids": [(6, 0, (exempt_tax | withholding_tax).ids)],
            },
            currency_id=usd.id,
            timbro_withholding_authority_reference="AUTH-ISR-47",
        )
        foreign_payment.action_post()
        foreign_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", foreign_payment.id)], limit=1)
        foreign_request = json.loads(foreign_row.payload_json)
        effective_rate = Decimal(foreign_request["foreignCurrency"]["exchangeRate"])
        self.assertEqual(foreign_request["type"], "E47")
        self.assertEqual(foreign_request["currency"], "DOP")
        self.assertEqual(foreign_request["foreignCurrency"]["currencyCode"], "USD")
        self.assertEqual(effective_rate, Decimal(str(exchange_rate)).quantize(Decimal("0.0001")))
        self.assertEqual(
            foreign_request["foreignPayee"], {"foreignId": "US-PAYEE-47", "legalName": "Foreign service payee"}
        )
        self.assertEqual(
            foreign_request["withholdingBasis"],
            {"basisKind": "dominican_source_income", "authorityReference": "AUTH-ISR-47"},
        )
        self.assertEqual(foreign_request["items"][0]["kind"], "service")
        self.assertEqual(
            Decimal(foreign_request["items"][0]["unitPrice"]),
            (Decimal("1000") * effective_rate).quantize(Decimal("0.0001")),
        )
        self.assertEqual(
            Decimal(foreign_request["items"][0]["incomeTaxWithheld"]),
            (Decimal("270") * effective_rate).quantize(Decimal("0.01")),
        )
        self.assertEqual(
            Decimal(foreign_request["expectedTotals"]["total"]),
            (Decimal("1000") * effective_rate).quantize(Decimal("0.01")),
        )

        service_product = self.env["product.product"].create(
            {
                "name": "Foreign professional service, zero ISR",
                "type": "service",
            }
        )
        service = self._purchase_invoice(
            "47",
            foreign_payee,
            {
                "name": "Foreign professional service without ISR",
                "product_id": service_product.id,
                "account_id": expense.id,
                "quantity": 1,
                "price_unit": 100,
                "tax_ids": [(6, 0, exempt_tax.ids)],
            },
            timbro_withholding_authority_reference="AUTH-ISR-47",
        )
        service.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", service.id)], limit=1)
        self.assertEqual(row.state, "pending")
        self.assertEqual(service.timbro_operation_status, "queued")
        zero_isr_request = json.loads(row.payload_json)
        self.assertEqual(zero_isr_request["type"], "E47")
        self.assertEqual(zero_isr_request["items"][0]["kind"], "service")
        self.assertEqual(zero_isr_request["items"][0]["incomeTaxWithheld"], "0.00")

    def test_post_maps_e44_complete_intent_with_explicit_eligibility(self):
        self.company.write(
            {
                "phone": "809-555-0100",
                "email": "issuer@example.com",
                "website": "https://issuer.example",
            }
        )
        exempt_tax = self.env["account.tax"].create(
            {
                "name": "Timbro E44 exempt",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "exempt",
            }
        )
        additional_tax = self.env["account.tax"].create(
            {
                "name": "Timbro E44 code 001",
                "amount": 10,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": self.company.id,
                "timbro_special_regime_additional_code": "001",
            }
        )
        partner = self.env["res.partner"].create({"name": "Special regime buyer", "vat": "101010101"})
        move = self._invoice(
            document_type="44",
            partner=partner,
            timbro_special_regime_basis_kind="special_law",
            timbro_special_regime_authority_reference="Ley 8-90",
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "name": "Exempt service",
                        "account_id": self.income.id,
                        "quantity": 1,
                        "price_unit": 100,
                        "tax_ids": [(6, 0, (exempt_tax | additional_tax).ids)],
                    },
                )
            ],
        )
        move.action_post()
        payload = __import__("json").loads(
            self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1).payload_json
        )
        self.assertEqual(payload["type"], "E44")
        self.assertEqual(
            payload["buyer"], {"kind": "domestic", "taxId": "101010101", "legalName": "Special regime buyer"}
        )
        self.assertEqual(payload["eligibility"], {"basisKind": "special_law", "authorityReference": "Ley 8-90"})
        self.assertEqual(payload["items"][0]["unitPrice"], "100.0000")
        self.assertEqual(payload["items"][0]["additionalTaxCodes"], ["001"])
        self.assertEqual(
            payload["expectedTotals"], {"net": "100.00", "tax": "10.00", "total": "110.00", "nonBillable": "0.00"}
        )
        self.assertNotIn("tax", payload["items"][0])
        self.assertEqual(payload["incomeType"], "01")

    def test_post_maps_e46_foreign_customer_and_export_eligibility(self):
        self.company.currency_id = self.dop
        self.company.write(
            {
                "phone": "809-555-0100",
                "email": "issuer@example.com",
                "website": "https://issuer.example",
            }
        )
        zero_tax = self.env["account.tax"].create(
            {
                "name": "Timbro E46 zero",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "zero_rated",
            }
        )
        country = self.env["res.country"].search([("code", "=", "US")], limit=1)
        partner = self.env["res.partner"].create(
            {"name": "Export customer", "vat": "US-TAX-46", "country_id": country.id}
        )
        usd = self.env.ref("base.USD")
        usd.active = True
        today = fields.Date.today()
        rate_row = self.env["res.currency.rate"].search(
            [("currency_id", "=", usd.id), ("company_id", "=", self.company.id), ("name", "=", today)],
            limit=1,
        )
        if rate_row:
            rate_row.write({"rate": 0.5})
        else:
            self.env["res.currency.rate"].create(
                {"name": today, "rate": 0.5, "currency_id": usd.id, "company_id": self.company.id}
            )
        exchange_rate = usd._get_conversion_rate(usd, self.dop, self.company, today)
        self.assertNotEqual(exchange_rate, 1.0)
        move = self._invoice(
            document_type="46",
            partner=partner,
            currency_id=usd.id,
            timbro_exporter_kind="national_exporter",
            timbro_export_authority_reference="RNC 131793916",
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "name": "Exported good",
                        "account_id": self.income.id,
                        "quantity": 2,
                        "price_unit": 500,
                        "tax_ids": [(6, 0, zero_tax.ids)],
                    },
                )
            ],
        )
        move.action_post()
        payload = __import__("json").loads(
            self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1).payload_json
        )
        effective_rate = Decimal(payload["foreignCurrency"]["exchangeRate"])
        self.assertEqual(payload["type"], "E46")
        self.assertEqual(payload["currency"], "DOP")
        self.assertEqual(payload["foreignCurrency"]["currencyCode"], "USD")
        self.assertEqual(effective_rate, Decimal(str(exchange_rate)).quantize(Decimal("0.0001")))
        self.assertEqual(
            payload["buyer"], {"kind": "foreign", "foreignId": "US-TAX-46", "legalName": "Export customer"}
        )
        self.assertEqual(
            payload["eligibility"], {"exporterKind": "national_exporter", "authorityReference": "RNC 131793916"}
        )
        self.assertEqual(payload["items"][0]["kind"], "good")
        self.assertEqual(
            payload["items"][0]["unitPrice"],
            format((Decimal("500") * effective_rate).quantize(Decimal("0.0001")), ".4f"),
        )
        self.assertEqual(
            payload["expectedTotals"]["total"],
            format((Decimal("1000") * effective_rate).quantize(Decimal("0.01")), ".2f"),
        )
        self.assertNotIn("tax", payload["items"][0])

    def test_legal_tip_tax_is_separate_and_reconciles_posted_totals(self):
        legal_tip_tax = self.env["account.tax"].create(
            {
                "name": "Timbro legal tip",
                "amount": 10,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include": False,
                "company_id": self.company.id,
                "l10n_do_fiscal_additional_tax": "legal_tip",
            }
        )
        move = self._invoice(
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "name": "Coffee",
                        "account_id": self.income.id,
                        "quantity": 1,
                        "price_unit": 100,
                        "discount": 10,
                        "tax_ids": [(6, 0, (self.tax | legal_tip_tax).ids)],
                    },
                ),
                (
                    0,
                    0,
                    {
                        "name": "Sugar",
                        "account_id": self.income.id,
                        "quantity": 1,
                        "price_unit": 100,
                        "tax_ids": [(6, 0, self.tax.ids)],
                    },
                ),
            ]
        )
        move.action_post()
        self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        sale = self._sale_wire(move)
        tip_line = next(line for line in sale["items"] if line.get("legalTip"))
        ordinary_line = next(line for line in sale["items"] if not line.get("legalTip"))
        self.assertEqual(tip_line["unitPrice"], "90.0000")
        self.assertEqual(ordinary_line["unitPrice"], "100.0000")
        self.assertAlmostEqual(move.amount_total, 233.2, places=2)

    def test_legal_tip_uses_exclusive_profile_for_sixteen_percent_and_zero_lines(self):
        legal_tip_tax = self.env["account.tax"].create(
            {
                "name": "Timbro legal tip by bucket",
                "amount": 10,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include": False,
                "company_id": self.company.id,
                "l10n_do_fiscal_additional_tax": "legal_tip",
            }
        )
        cases = (
            ("ITBIS 16", 16, "itbis_16", 126.0),
            ("Zero rated", 0, "zero_rated", 110.0),
            ("Exempt", 0, "exempt", 110.0),
        )
        for label, amount, treatment, expected_total in cases:
            with self.subTest(treatment=treatment):
                base_tax = self.env["account.tax"].create(
                    {
                        "name": f"Timbro {label}",
                        "amount": amount,
                        "amount_type": "percent",
                        "type_tax_use": "sale",
                        "price_include": False,
                        "company_id": self.company.id,
                        "l10n_do_fiscal_tax_treatment": treatment,
                    }
                )
                move = self._invoice(
                    invoice_line_ids=[
                        (
                            0,
                            0,
                            {
                                "name": label,
                                "account_id": self.income.id,
                                "quantity": 1,
                                "price_unit": 100,
                                "tax_ids": [(6, 0, (base_tax | legal_tip_tax).ids)],
                            },
                        )
                    ]
                )
                move.action_post()
                self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
                sale = self._sale_wire(move)
                self.assertEqual(sale["items"][0]["unitPrice"], "100.0000")
                self.assertEqual(sale["items"][0]["tax"]["kind"], treatment)
                self.assertTrue(sale["items"][0]["legalTip"])
                self.assertAlmostEqual(move.amount_total, expected_total, places=2)

    def test_quantity_three_price_included_itbis_legal_tip_is_sent_tax_inclusive(self):
        included_tax = self.env["account.tax"].create(
            {
                "name": "Timbro ITBIS 18 included",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include_override": "tax_included",
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "itbis_18",
            }
        )
        legal_tip_tax = self.env["account.tax"].create(
            {
                "name": "Timbro included-line legal tip",
                "amount": 10,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include": False,
                "company_id": self.company.id,
                "l10n_do_fiscal_additional_tax": "legal_tip",
            }
        )
        move = self._invoice(
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "name": "Inclusive coffee",
                        "account_id": self.income.id,
                        "quantity": 3,
                        "price_unit": 100,
                        "tax_ids": [(6, 0, (included_tax | legal_tip_tax).ids)],
                    },
                )
            ]
        )
        move.action_post()

        self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        sale = self._sale_wire(move)
        self.assertEqual(sale["items"][0]["unitPrice"], "100.0000")
        self.assertTrue(sale["items"][0]["tax"]["included"])
        self.assertTrue(sale["items"][0]["legalTip"])
        self.assertAlmostEqual(move.amount_untaxed, 254.24, places=2)
        self.assertAlmostEqual(move.amount_tax, 71.18, places=2)
        self.assertAlmostEqual(move.amount_total, 325.42, places=2)
        tax_lines = move.line_ids.filtered(lambda line: line.tax_line_id)
        itbis_amount = sum(abs(line.amount_currency) for line in tax_lines if line.tax_line_id == included_tax)
        tip_amount = sum(abs(line.amount_currency) for line in tax_lines if line.tax_line_id == legal_tip_tax)
        self.assertAlmostEqual(itbis_amount, 45.76, places=2)
        self.assertAlmostEqual(tip_amount, 25.42, places=2)

    def test_legal_tip_foreign_currency_is_rejected(self):
        legal_tip_tax = self.env["account.tax"].create(
            {
                "name": "Timbro legal tip foreign",
                "amount": 10,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include": False,
                "company_id": self.company.id,
                "l10n_do_fiscal_additional_tax": "legal_tip",
            }
        )
        usd = self.env["res.currency"].search([("name", "=", "USD")], limit=1)
        move = self._invoice(
            currency_id=usd.id,
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "name": "Coffee",
                        "account_id": self.income.id,
                        "quantity": 1,
                        "price_unit": 100,
                        "tax_ids": [(6, 0, (self.tax | legal_tip_tax).ids)],
                    },
                )
            ],
        )
        with self.assertRaises(UserError):
            move.action_post()

    def test_legal_tip_on_exempt_line_reconciles_without_itbis(self):
        exempt_tax = self.env["account.tax"].create(
            {
                "name": "Timbro exempt",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include": False,
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "exempt",
            }
        )
        legal_tip_tax = self.env["account.tax"].create(
            {
                "name": "Timbro legal tip exempt",
                "amount": 10,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include": False,
                "company_id": self.company.id,
                "l10n_do_fiscal_additional_tax": "legal_tip",
            }
        )
        move = self._invoice(
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "name": "Exempt water",
                        "account_id": self.income.id,
                        "quantity": 1,
                        "price_unit": 100,
                        "discount": 10,
                        "tax_ids": [(6, 0, (exempt_tax | legal_tip_tax).ids)],
                    },
                )
            ]
        )
        move.action_post()
        self.assertEqual(move.state, "posted")
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)]).ensure_one()
        request = json.loads(row.payload_json)
        self.assertEqual(request["items"][0]["tax"], {"kind": "exempt"})
        self.assertTrue(request["items"][0]["legalTip"])
        self.assertEqual(
            request["expectedTotals"], {"net": "90.00", "tax": "9.00", "total": "99.00", "nonBillable": "0.00"}
        )

    def test_external_sequence_is_explicit_in_canonical_invoice_request(self):
        self.company.timbro_numbering_mode = "external"
        partner = self.env["res.partner"].create({"name": "Taxpayer expiry", "vat": "101010101"})
        move = self._invoice(
            document_type="31",
            partner=partner,
            timbro_external_fiscal_number="E319100000001",
            timbro_external_sequence_expires_on="2028-12-31",
        )
        move.action_post()
        self.assertEqual(move.state, "posted")
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)]).ensure_one()
        request = json.loads(row.payload_json)
        self.assertEqual(request["type"], "E31")
        self.assertEqual(request["numbering"], {"eNcf": "E319100000001", "sequenceExpiresOn": "2028-12-31"})
        self.assertEqual(request["source"], {"id": move.timbro_source_id, "version": move.timbro_source_version})

    def test_central_mode_ignores_stale_external_values_and_preserves_history(self):
        self.company.timbro_numbering_mode = "external"
        partner = self.env["res.partner"].create({"name": "Central after external", "vat": "101010101"})
        move = self._invoice(
            document_type="31",
            partner=partner,
            timbro_external_fiscal_number="E319100000002",
            timbro_external_sequence_expires_on="2028-12-31",
        )
        self.company.timbro_numbering_mode = "central"
        snapshot = move._timbro_snapshot()
        self.assertNotIn("external_fiscal_number", snapshot)
        self.assertNotIn("sequence_expires_on", snapshot)
        move.action_post()
        payload = __import__("json").loads(
            self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1).payload_json
        )
        self.assertNotIn("numberingInstruction", payload)
        self.assertEqual(payload["type"], "E31")
        self.assertEqual(move.timbro_external_fiscal_number, "E319100000002")
        self.assertEqual(str(move.timbro_external_sequence_expires_on), "2028-12-31")

        stale_expiry = self._invoice(timbro_external_sequence_expires_on="2029-12-31")
        stale_expiry.action_post()
        stale_payload = __import__("json").loads(
            self.env["l10n_do_timbro.outbox"].search([("move_id", "=", stale_expiry.id)], limit=1).payload_json
        )
        self.assertNotIn("numberingInstruction", stale_payload)

    def test_non_billable_line_is_excluded_from_declared_billable_totals(self):
        non_billable_tax = self.env["account.tax"].create(
            {
                "name": "Timbro non-billable",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include": False,
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "non_billable",
            }
        )
        move = self._invoice(
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "name": "Deposit",
                        "account_id": self.income.id,
                        "quantity": 1,
                        "price_unit": 50,
                        "discount": 10,
                        "tax_ids": [(6, 0, non_billable_tax.ids)],
                    },
                )
            ]
        )
        move.action_post()
        self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        sale = self._sale_wire(move)
        self.assertEqual(sale["items"][0]["tax"]["kind"], "non_billable")
        self.assertEqual(sale["expectedTotals"]["nonBillable"], "45.00")

    def test_supported_document_families_and_adjustment_reference(self):
        partner = self.env["res.partner"].create(
            {"name": "Taxpayer E31", "vat": "101010101", "email": "buyer@example.test"}
        )
        e31 = self._invoice(
            document_type="31",
            partner=partner,
        )
        e31.action_post()
        e31_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", e31.id)], limit=1)
        e31_request = __import__("json").loads(e31_row.payload_json)
        self.assertEqual(e31_request["type"], "E31")
        self.assertEqual(e31_request["invoiceReference"], e31.timbro_source_id)

        government_service = self.env["product.product"].create(
            {"name": "Government support", "type": "service", "default_code": "GOV-SVC-45"}
        )
        legal_tip_tax = self.env["account.tax"].create(
            {
                "name": "E45 legal tip",
                "amount": 10,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include": False,
                "company_id": self.company.id,
                "l10n_do_fiscal_additional_tax": "legal_tip",
            }
        )
        e45 = self._invoice(
            document_type="45",
            partner=partner,
            timbro_government_entity_kind="central_government",
            timbro_government_authority_reference="AUTH-45",
            invoice_line_ids=[
                (
                    0,
                    0,
                    {
                        "product_id": government_service.id,
                        "name": "Government support",
                        "account_id": self.income.id,
                        "quantity": 1,
                        "price_unit": 100,
                        "tax_ids": [(6, 0, (self.tax | legal_tip_tax).ids)],
                    },
                )
            ],
        )
        e45.action_post()
        e45_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", e45.id)], limit=1)
        e45_request = __import__("json").loads(e45_row.payload_json)
        self.assertEqual(e45_request["type"], "E45")
        self.assertEqual(e45_request["invoiceReference"], e45.timbro_source_id)
        self.assertEqual(e45_request["source"], {"id": e45.timbro_source_id, "version": e45.timbro_source_version})
        self.assertEqual(e45_request["currency"], "DOP")
        self.assertEqual(e45_request["buyer"]["taxId"], "101010101")
        self.assertEqual(e45_request["buyer"]["legalName"], "Taxpayer E31")
        self.assertEqual(e45_request["buyer"]["email"], "buyer@example.test")
        self.assertEqual(
            e45_request["governmentEligibility"],
            {"entityKind": "central_government", "authorityReference": "AUTH-45"},
        )
        self.assertEqual(e45_request["items"][0]["itemCodes"], [{"typeCode": "Interna", "code": "GOV-SVC-45"}])
        self.assertEqual(e45_request["items"][0]["tax"], {"kind": "itbis_18", "included": False})
        self.assertTrue(e45_request["items"][0]["legalTip"])
        self.assertEqual(e45_request["items"][0]["unitPrice"], "100.0000")
        self.assertEqual(e45_request["expectedTotals"]["total"], f"{e45.amount_total:.2f}")
        self.assertEqual(e45_request["pdfLayout"], "a4")
        if e45.l10n_do_fiscal_income_type:
            self.assertEqual(e45_request["incomeType"], e45.l10n_do_fiscal_income_type)
        else:
            self.assertNotIn("incomeType", e45_request)
        external_e45 = build_issue_request(
            {
                **e45._timbro_snapshot(),
                "external_fiscal_number": "E450000000001",
                "sequence_expires_on": "2027-12-31",
            },
            numbering_mode="external",
        )
        self.assertEqual(
            external_e45["numbering"],
            {"eNcf": "E450000000001", "sequenceExpiresOn": "2027-12-31"},
        )

        e31.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_operation_id": "11111111-1111-1111-1111-111111111111",
                "timbro_operation_status": "accepted",
                "timbro_fiscal_number": "E310000000001",
            }
        )
        credit = self._invoice(
            document_type="34",
            move_type="out_refund",
            partner=partner,
            reversed_entry_id=e31.id,
            timbro_adjustment_reason="Returned goods",
            timbro_adjustment_correction="correct_amounts",
        )
        credit.action_post()
        credit_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", credit.id)], limit=1)
        credit_request = __import__("json").loads(credit_row.payload_json)
        self.assertEqual(credit_request["type"], "E34")
        self.assertEqual(credit_request["originalInvoiceId"], e31.timbro_operation_id)
        self.assertEqual(credit_request["modificationCode"], "3")
        self.assertNotIn("buyer", credit_request)
        self.assertNotIn("allocations", credit_request["paymentTerms"])

        debit = self._invoice(
            document_type="33",
            partner=partner,
            debit_origin_id=e31.id,
            timbro_adjustment_reason="Additional charge",
            timbro_adjustment_correction="correct_amounts",
        )
        debit.action_post()
        debit_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", debit.id)], limit=1)
        debit_request = __import__("json").loads(debit_row.payload_json)
        self.assertEqual(debit_request["type"], "E33")
        self.assertEqual(debit_request["originalInvoiceId"], e31.timbro_operation_id)
        self.assertEqual(debit_request["modificationCode"], "3")

        nonzero_text_credit = self._invoice(
            document_type="34",
            move_type="out_refund",
            partner=partner,
            reversed_entry_id=e31.id,
            timbro_adjustment_reason="Correct description",
            timbro_adjustment_correction="correct_text",
        )
        nonzero_text_credit.action_post()
        text_credit_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", nonzero_text_credit.id)], limit=1)
        self.assertEqual(
            __import__("json").loads(text_credit_row.payload_json)["modificationCode"],
            "2",
        )

        for document_type in ("44", "46"):
            unsupported = self._invoice(document_type=document_type, partner=partner)
            with self.assertRaises(UserError):
                unsupported.action_post()

    def test_customer_po_reference_is_not_inferred_or_mutable_after_acceptance(self):
        partner = self.env["res.partner"].create({"name": "Taxpayer with buyer PO", "vat": "101010101"})
        original = self._invoice(
            document_type="31",
            partner=partner,
            timbro_buyer_purchase_order_number="PO-ORIGINAL-31",
        )
        self.assertFalse(original.copy().timbro_buyer_purchase_order_number)
        self.assertEqual(
            original.copy(
                {"timbro_buyer_purchase_order_number": "PO-EXPLICIT-COPY"}
            ).timbro_buyer_purchase_order_number,
            "PO-EXPLICIT-COPY",
        )
        with self.assertRaisesRegex(MappingError, "todavía no admite todos los datos del cliente"):
            original._timbro_issue_request()

    def test_customer_po_reference_refuses_unsupported_snapshot_before_queue(self):
        partner = self.env["res.partner"].create({"name": "Anonymous customer", "vat": False})
        move = self._invoice(
            document_type="32",
            partner=partner,
            timbro_buyer_purchase_order_number="PO-UNSUPPORTED-32",
        )
        with self.assertRaisesRegex(UserError, "customer PO reference"):
            with self.cr.savepoint():
                move.action_post()
        move.invalidate_recordset(["state"])
        self.assertEqual(move.state, "draft")
        self.assertFalse(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", move.id)]))

        anonymous_e31 = self._invoice(document_type="31", partner=partner)
        with self.assertRaisesRegex(UserError, "necesita un cliente dominicano identificado"):
            with self.cr.savepoint():
                anonymous_e31.action_post()
        anonymous_e31.invalidate_recordset(["state"])
        self.assertEqual(anonymous_e31.state, "draft")
        self.assertFalse(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", anonymous_e31.id)]))

        foreign_buyer = self.env["res.partner"].create(
            {
                "name": "Foreign buyer",
                "vat": "PASSPORT-123",
                "timbro_fiscal_identity_kind": "foreign",
            }
        )
        foreign_e31 = self._invoice(
            document_type="31",
            partner=foreign_buyer,
            timbro_buyer_purchase_order_number="PO-FOREIGN-31",
        )
        with self.assertRaisesRegex(UserError, "customer PO reference"):
            with self.cr.savepoint():
                foreign_e31.action_post()
        foreign_e31.invalidate_recordset(["state"])
        self.assertEqual(foreign_e31.state, "draft")
        self.assertFalse(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", foreign_e31.id)]))

        taxpayer = self.env["res.partner"].create({"name": "Domestic buyer", "vat": "101010101"})
        unsupported_e31_po = self._invoice(
            document_type="31",
            partner=taxpayer,
            timbro_buyer_purchase_order_number="P" * 21,
        )
        with self.assertRaisesRegex(UserError, "todavía no admite todos los datos del cliente"):
            with self.cr.savepoint():
                unsupported_e31_po.action_post()
        unsupported_e31_po.invalidate_recordset(["state"])
        self.assertEqual(unsupported_e31_po.state, "draft")
        self.assertFalse(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", unsupported_e31_po.id)]))

        unsupported_type = self._invoice(
            document_type="44",
            partner=taxpayer,
            timbro_buyer_purchase_order_number="PO-UNSUPPORTED-44",
        )
        with self.assertRaisesRegex(UserError, "supported only for domestic E31 invoices and E34 credit notes"):
            with self.cr.savepoint():
                unsupported_type.action_post()
        unsupported_type.invalidate_recordset(["state"])
        self.assertEqual(unsupported_type.state, "draft")
        self.assertFalse(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", unsupported_type.id)]))

        supplier = self.env["res.partner"].create(
            {
                "name": "Purchase supplier",
                "vat": "131880681",
                "email": "supplier@example.com",
                "street": "Santo Domingo",
                "timbro_municipality_code": "010100",
                "timbro_province_code": "010000",
            }
        )
        exempt_purchase_tax = self.env["account.tax"].create(
            {
                "name": "Customer PO guard E41 exempt",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "exempt",
            }
        )
        expense = self.env["account.account"].search(
            [
                ("account_type", "=", "expense"),
                ("company_ids", "in", self.company.ids),
            ],
            limit=1,
        )
        e41 = self._purchase_invoice(
            "41",
            supplier,
            {
                "name": "Goods with unsupported customer PO",
                "account_id": expense.id,
                "quantity": 1,
                "price_unit": 100,
                "tax_ids": [(6, 0, exempt_purchase_tax.ids)],
            },
            timbro_buyer_purchase_order_number="PO-UNSUPPORTED-41",
        )
        with self.assertRaisesRegex(UserError, "supported only for domestic E31 invoices and E34 credit notes"):
            with self.cr.savepoint():
                e41.action_post()
        e41.invalidate_recordset(["state"])
        self.assertEqual(e41.state, "draft")
        self.assertFalse(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", e41.id)]))

        e47 = self._purchase_invoice(
            "47",
            supplier,
            {
                "name": "Foreign payment with unsupported customer PO",
                "account_id": expense.id,
                "quantity": 1,
                "price_unit": 100,
                "tax_ids": [(6, 0, exempt_purchase_tax.ids)],
            },
            timbro_buyer_purchase_order_number="PO-UNSUPPORTED-47",
        )
        with self.assertRaisesRegex(UserError, "supported only for domestic E31 invoices and E34 credit notes"):
            with self.cr.savepoint():
                e47.action_post()
        e47.invalidate_recordset(["state"])
        self.assertEqual(e47.state, "draft")
        self.assertFalse(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", e47.id)]))

    def test_customer_po_reference_label_and_refusal_are_translated(self):
        self.env["res.lang"]._activate_lang("es_ES")
        self.env["ir.module.module"].search(
            [
                ("name", "=", "l10n_do_timbro"),
            ]
        )._update_translations(filter_lang="es_ES")
        Move = self.env["account.move"]
        english = Move.with_context(lang="en_US").fields_get(
            ["timbro_buyer_purchase_order_number"],
            attributes=["string"],
        )["timbro_buyer_purchase_order_number"]["string"]
        spanish = Move.with_context(lang="es_ES").fields_get(
            ["timbro_buyer_purchase_order_number"],
            attributes=["string"],
        )["timbro_buyer_purchase_order_number"]["string"]
        self.assertEqual(english, "Customer PO reference")
        self.assertEqual(spanish, "Referencia de OC del cliente")

        taxpayer = self.env["res.partner"].create({"name": "Comprador dominicano", "vat": "101010101"})
        unsupported = self._invoice(
            document_type="44",
            partner=taxpayer,
            timbro_buyer_purchase_order_number="PO-UNSUPPORTED-44",
        )
        with self.assertRaisesRegex(UserError, "La referencia de OC del cliente solo se admite"):
            with self.cr.savepoint():
                unsupported.with_context(lang="es_ES").action_post()

    def test_credit_notes_reference_special_regime_and_export_sales(self):
        def service_line(treatment):
            tax = self.env["account.tax"].create(
                {
                    "name": f"Timbro {treatment} adjustment family",
                    "amount": 0,
                    "amount_type": "percent",
                    "type_tax_use": "sale",
                    "price_include": False,
                    "company_id": self.company.id,
                    "l10n_do_fiscal_tax_treatment": treatment,
                }
            )
            return [
                (
                    0,
                    0,
                    {
                        "name": "Service",
                        "account_id": self.income.id,
                        "quantity": 1,
                        "price_unit": 100,
                        "tax_ids": [(6, 0, tax.ids)],
                    },
                )
            ]

        lines_by_type = {"44": service_line("exempt"), "46": service_line("zero_rated")}
        cases = (
            (
                "44",
                self.env["res.partner"].create(
                    {
                        "name": "Foreign diplomat",
                        "vat": "PASSPORT-44",
                        "timbro_fiscal_identity_kind": "foreign",
                        "timbro_e44_buyer_kind": "foreign_diplomat",
                    }
                ),
                {
                    "timbro_special_regime_basis_kind": "special_law",
                    "timbro_special_regime_authority_reference": "LAW-44",
                },
            ),
            (
                "46",
                self.env["res.partner"].create(
                    {
                        "name": "Foreign export customer",
                        "vat": "PASSPORT-46",
                        "timbro_fiscal_identity_kind": "foreign",
                    }
                ),
                {
                    "timbro_exporter_kind": "national_exporter",
                    "timbro_export_authority_reference": "EXPORT-46",
                },
            ),
        )
        for index, (document_type, partner, original_values) in enumerate(cases, start=1):
            original = self._invoice(
                document_type=document_type,
                partner=partner,
                invoice_line_ids=lines_by_type[document_type],
                **original_values,
            )
            original.action_post()
            operation_id = f"00000000-0000-4000-8000-{index:012d}"
            original.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
                {
                    "timbro_operation_id": operation_id,
                    "timbro_operation_status": "accepted",
                    "timbro_fiscal_number": f"E{document_type}{index:010d}",
                }
            )
            note = self._invoice(
                document_type="34",
                move_type="out_refund",
                partner=partner,
                reversed_entry_id=original.id,
                invoice_line_ids=lines_by_type[document_type],
                timbro_adjustment_reason="Returned service",
                timbro_adjustment_correction="correct_amounts",
            )
            note.action_post()
            request = __import__("json").loads(
                self.env["l10n_do_timbro.outbox"].search([("move_id", "=", note.id)], limit=1).payload_json
            )
            self.assertEqual(request["originalInvoiceId"], operation_id)
            self.assertNotIn("buyer", request)

    def test_outbox_ordinary_mutation_is_forbidden_and_lease_is_fenced(self):
        move = self._invoice()
        move.action_post()
        outbox = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        with self.assertRaises(AccessError):
            outbox.with_context(timbro_internal_outbox=False).write({"payload_json": "{}"})
        with self.assertRaises(AccessError):
            outbox.with_user(self.account_user).with_context(timbro_internal_outbox=True).write(
                {
                    "payload_json": "{}",
                }
            )
        with self.assertRaises(AccessError):
            move.with_user(self.account_user).with_context(l10n_do_timbro_internal_projection=True).write(
                {
                    "timbro_fiscal_number": "E320000000001",
                }
            )
        outbox.sudo().with_context(timbro_internal_outbox=True).write(
            {"state": "processing", "lease_token": "new-token"}
        )
        with self.assertRaises(LeaseLost):
            outbox._fenced_write("stale-token", {"state": "succeeded"})

    def test_other_company_manager_cannot_read_numbering_readiness(self):
        row = (
            self.env["l10n_do_timbro.numbering_readiness"]
            .sudo()
            .search(
                [
                    ("company_id", "=", self.company.id),
                    ("document_type", "=", "32"),
                ]
            )
        )
        self.assertTrue(row)
        other_company = self.env["res.company"].create({"name": "Timbro other company"})
        other_user = (
            self.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Other company Timbro manager",
                    "login": "timbro-other-company-manager",
                    "company_id": other_company.id,
                    "company_ids": [Command.set(other_company.ids)],
                    "group_ids": [
                        Command.set(
                            [
                                self.env.ref("account.group_account_user").id,
                                self.env.ref("account.group_account_manager").id,
                            ]
                        )
                    ],
                }
            )
        )
        Readiness = self.env["l10n_do_timbro.numbering_readiness"].with_user(other_user)
        self.assertFalse(Readiness.search([("id", "=", row.id)]))
        with self.assertRaises(AccessError):
            Readiness.browse(row.id).read(["status"])

    def test_company_rule_hides_other_company_payload(self):
        company_two = self.env["res.company"].sudo().create({"name": "Timbro Other Company"})
        journal_two = (
            self.env["account.journal"]
            .sudo()
            .create(
                {
                    "name": "Other Sale",
                    "code": "T2S",
                    "type": "sale",
                    "company_id": company_two.id,
                }
            )
        )
        move_two = (
            self.env["account.move"]
            .sudo()
            .create(
                {
                    "move_type": "entry",
                    "company_id": company_two.id,
                    "journal_id": journal_two.id,
                }
            )
        )
        request = {
            "source": {"id": f"odoo:{company_two.id}:sandbox:account.move:{move_two.id}", "version": "v1"},
            "document": {"private": "company-two"},
        }
        self.env["l10n_do_timbro.outbox"].sudo()._create_from_move(move_two, request)
        visible = (
            self.env["l10n_do_timbro.outbox"]
            .with_user(self.account_user)
            .with_context(allowed_company_ids=[self.company.id])
            .search([])
        )
        self.assertNotIn(move_two.id, visible.mapped("move_id").ids)

    def test_external_number_is_valid_unique_and_immutable_after_post(self):
        self.company.timbro_numbering_mode = "external"
        first = self._invoice()
        second = self._invoice()
        # Keep this fixture range separate from the projection operation
        # fixtures and from the merchant examples used by the module.
        first_number = f"E32{9000000000 + first.id:010d}"
        second_number = f"E32{9000000000 + first.id + 1:010d}"
        first.write({"timbro_external_fiscal_number": first_number})
        with self.assertRaises(IntegrityError):
            second.write({"timbro_external_fiscal_number": first_number})
            self.env.flush_all()
        with self.assertRaises(ValidationError):
            second.write({"timbro_external_fiscal_number": "E32bad"})
        with self.assertRaises(ValidationError):
            second.write({"timbro_external_fiscal_number": "E310000000002"})
        first.action_post()
        with self.assertRaises(UserError):
            first.write({"timbro_external_fiscal_number": second_number})
        with self.assertRaises(UserError):
            first.write({"timbro_external_sequence_expires_on": "2029-12-31"})

    def test_external_purchase_family_numbers_share_create_and_write_validation(self):
        self.company.timbro_numbering_mode = "external"
        supplier = self.env["res.partner"].create(
            {"name": "External numbering supplier", "country_id": self.env.ref("base.do").id}
        )
        expense = self.env["account.account"].search(
            [("account_type", "=", "expense"), ("company_ids", "in", self.company.ids)], limit=1
        )
        self.assertTrue(expense)
        moves = self.env["account.move"]
        for code in ("41", "43", "47"):
            with self.subTest(code=code):
                line = {"name": "Numbering validation", "account_id": expense.id, "price_unit": 100}
                expiry = "2029-12-31" if code != "43" else False
                created = self._purchase_invoice(
                    code,
                    supplier,
                    line,
                    timbro_external_sequence_expires_on=expiry,
                    timbro_external_fiscal_number=f"E{code}7000000001",
                )
                updated = self._purchase_invoice(code, supplier, line)
                updated.write(
                    {
                        "timbro_external_fiscal_number": f"E{code}7000000002",
                        "timbro_external_sequence_expires_on": expiry,
                    }
                )
                self.env.flush_all()
                self.assertEqual(created.timbro_external_fiscal_number, f"E{code}7000000001")
                self.assertEqual(updated.timbro_external_fiscal_number, f"E{code}7000000002")
                moves |= created | updated
        self.assertEqual(set(moves.mapped("state")), {"draft"})
        self.assertFalse(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "in", moves.ids)]))

    def test_pending_module_change_refuses_external_number_and_new_source(self):
        move = self._invoice()
        request = move._timbro_issue_request()
        self.company.timbro_numbering_mode = "external"
        number = f"E32{7000000000 + move.id:010d}"
        module = self.env["ir.module.module"].search([("name", "=", "l10n_do_timbro")], limit=1)
        module.write({"state": "to upgrade"})
        expected_error = "Finish or cancel the module operation"
        Move = self.env["account.move"]
        Outbox = self.env["l10n_do_timbro.outbox"]
        move_count = Move.search_count([])
        outbox_count = Outbox.search_count([])

        with self.assertRaisesRegex(UserError, expected_error), self.env.cr.savepoint():
            move.with_user(self.account_user).write({"timbro_external_fiscal_number": number})
        with self.assertRaisesRegex(UserError, expected_error), self.env.cr.savepoint():
            self._invoice(timbro_external_fiscal_number=f"E32{7000000001 + move.id:010d}")
        with self.assertRaisesRegex(UserError, expected_error), self.env.cr.savepoint():
            Outbox.sudo().with_context(timbro_internal_outbox=True)._create_from_move(move, request)

        move.invalidate_recordset()
        self.assertFalse(move.timbro_external_fiscal_number)
        self.assertEqual(move.state, "draft")
        self.assertEqual(Move.search_count([]), move_count)
        self.assertEqual(Outbox.search_count([]), outbox_count)

    def _projection(self, operation_id, outcome, signed_status, printed_status):
        fixture_numbers = {
            "op-pending": 8000000001,
            "op-ready": 8000000002,
            "op-unavailable": 8000000003,
            "op-stale": 8000000004,
        }
        fiscal_number = f"E32{fixture_numbers.get(operation_id, 8000000099):010d}"
        signed_document = {"status": "notApplicable" if signed_status == "not_applicable" else signed_status}
        if signed_status == "ready":
            signed_document.update(
                {
                    "byteLength": 8,
                    "mediaType": "application/xml",
                    "sha256": "a" * 64,
                }
            )
        printed_status = "notApplicable" if printed_status == "not_applicable" else printed_status
        printed_representation = {"status": printed_status}
        if printed_status == "pending":
            printed_representation["stage"] = "rendering"
        elif printed_status == "ready":
            printed_representation.update(
                {
                    "byteLength": 120,
                    "mediaType": "application/pdf",
                    "pageCount": 1,
                    "pdfSha256": "b" * 64,
                    "signedSourceSha256": "a" * 64,
                }
            )
        elif printed_status == "unavailable":
            printed_representation.update(
                {
                    "resultCode": "renderer_failed",
                }
            )
        return {
            "id": operation_id,
            "type": "E32",
            "status": {
                "accepted_with_findings": "acceptedWithObservations",
                "authority_rejected": "authorityRejected",
                "intervention_required": "operatorRequired",
                "outcome_unknown": "verifying",
            }.get(outcome, outcome),
            "fiscalIdentity": {"type": "E32", "eNcf": fiscal_number},
            "acceptedAt": "2026-09-11T15:30:00Z" if outcome in {"accepted", "accepted_with_findings"} else None,
            "files": {"xml": signed_document, "pdf": printed_representation},
            "diagnostics": [],
        }

    def _bind_projection(self, projection, request):
        projection.update(
            {
                "invoiceReference": request["invoiceReference"],
                "type": request["type"],
                "source": {**request["source"], "contentSha256": "d" * 64},
            }
        )
        if projection.get("fiscalIdentity"):
            fiscal_number = projection["fiscalIdentity"]["eNcf"]
            projection["fiscalIdentity"].update({"type": request["type"], "eNcf": request["type"] + fiscal_number[3:]})

    def _process_projection(self, projection, move=None):
        move = move or self._invoice()
        if move.state == "draft":
            move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        request = json.loads(row.payload_json)
        self._bind_projection(projection, request)
        row.sudo().with_context(timbro_internal_outbox=True).write(
            {"state": "processing", "lease_token": projection["id"]}
        )

        class FakeClient:
            invoices = property(lambda client: client)

            def issue(self, payload):
                return projection

            create = issue

            def retrieve(self, operation_id):
                return projection

            def find_invoice(self, invoice_reference):
                return None

            def download_xml(self, operation_id):

                return self.download(operation_id, "xml")

            def download_pdf(self, operation_id):

                return self.download(operation_id, "pdf")

            def download(self, operation_id, kind):
                if kind == "pdf":
                    return testing.invoice_pdf_download(
                        b"%PDF-1.7", invoice_id=operation_id, file_sha256="b" * 64, pdf_sha256="b" * 64
                    )
                return testing.invoice_xml_download(b"<signed/>", invoice_id=operation_id, file_sha256="a" * 64)

        with patch.object(type(row), "_client", return_value=FakeClient()):
            row._process_claimed()
        row.invalidate_recordset()
        move.invalidate_recordset()
        return move, row

    def test_new_invoice_admission_triggers_native_worker_once(self):
        move = self._invoice()
        cron = self.env.ref("l10n_do_timbro.ir_cron_timbro_outbox_drain")
        triggers = self.env["ir.cron.trigger"].sudo()
        domain = [("cron_id", "=", cron.id)]
        before = triggers.search_count(domain)
        move.action_post()
        self.assertEqual(triggers.search_count(domain), before + 1)
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])
        admitted = row._create_from_move(move, json.loads(row.payload_json))
        self.assertEqual(admitted, row)
        self.assertEqual(triggers.search_count(domain), before + 1)

    def test_healthy_invoice_wait_schedules_native_poll_without_failure_backoff(self):
        cron = self.env.ref("l10n_do_timbro.ir_cron_timbro_outbox_drain")
        for sequence, status in enumerate(("processing", "accepted", "accepted_with_findings"), start=20):
            with self.subTest(status=status):
                move = self._invoice()
                move.action_post()
                projection = self._projection(f"00000000-0000-4000-8000-{sequence:012d}", status, "pending", "pending")
                projection["fiscalIdentity"]["eNcf"] = f"E32{sequence:010d}"
                now = fields.Datetime.now()
                with patch.object(fields.Datetime, "now", return_value=now):
                    with patch.object(type(cron), "_trigger") as wake:
                        move, row = self._process_projection(projection, move=move)
                self.assertEqual(row.state, "retry")
                self.assertEqual(row.failure_count, 0)
                self.assertEqual(row.next_attempt_at, now + timedelta(seconds=5))
                wake.assert_called_once_with(at=row.next_attempt_at)
                self.assertFalse(row.lease_token)
                self.assertFalse(row.lease_until)
                self.assertEqual(move.timbro_operation_status, status)

    def test_native_invoice_status_check_retains_accepted_source(self):
        move, row = self._process_projection(self._projection("op-ready", "accepted", "ready", "ready"))
        self.account_user.group_ids = self.env.ref("account.group_account_user")
        retained = row.read(["payload_json", "source_id", "source_version", "operation_id", "attempt_count"])[0]
        source_count = self.env["l10n_do_timbro.outbox"].search_count([])
        cron = self.env.ref("l10n_do_timbro.ir_cron_timbro_outbox_drain")
        with patch.object(type(row), "_client", side_effect=AssertionError("No HTTP in invoice action")):
            with patch.object(type(cron), "_trigger") as wake:
                move.with_user(self.account_user).action_timbro_check_status()
        wake.assert_called_once()
        self.assertEqual(row.read(list(retained))[0], retained)
        self.assertEqual(row.state, "retry")
        self.assertEqual(move.timbro_operation_status, "accepted")
        self.assertEqual(move.timbro_artifact_archive_status, "ready")
        self.assertEqual(self.env["l10n_do_timbro.outbox"].search_count([]), source_count)

    def test_native_invoice_status_check_recovers_unknown_submission_without_new_intent(self):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])
        row.sudo().with_context(timbro_internal_outbox=True).write({"state": "retry", "attempt_count": 3})
        move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {"timbro_operation_status": "outcome_unknown"}
        )
        retained = row.read(["payload_json", "source_id", "source_version", "operation_id", "attempt_count"])[0]
        move.with_user(self.account_user).action_timbro_check_status()
        self.assertEqual(row.read(list(retained))[0], retained)
        self.assertEqual(move.timbro_operation_status, "outcome_unknown")
        self.assertFalse(row.operation_id)
        self.assertEqual(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", move.id)]), 1)

    def test_native_invoice_status_check_preserves_active_worker(self):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])
        row.sudo().with_context(timbro_internal_outbox=True).write(
            {"state": "processing", "lease_token": "active-owner", "attempt_count": 2}
        )
        retained = row.read(["state", "lease_token", "attempt_count", "next_attempt_at"])[0]
        move.with_user(self.account_user).action_timbro_check_status()
        self.assertEqual(row.read(list(retained))[0], retained)

    def test_native_invoice_status_check_refuses_unsubmitted_and_foreign_company(self):
        move = self._invoice()
        with self.assertRaisesRegex(UserError, "no retained Timbro submission"), self.env.cr.savepoint():
            move.with_user(self.account_user).action_timbro_check_status()
        move.action_post()
        other_company = self.env["res.company"].create({"name": "Other status company"})
        other_user = (
            self.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Other company accountant",
                    "login": "other-status-accountant",
                    "company_id": other_company.id,
                    "company_ids": [Command.set(other_company.ids)],
                    "group_ids": [Command.set(self.env.ref("account.group_account_user").ids)],
                }
            )
        )
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            move.with_user(other_user).with_context(allowed_company_ids=other_company.ids).action_timbro_check_status()

    def test_native_invoice_views_expose_fiscal_workflow_in_both_languages(self):
        Move = self.env["account.move"].with_user(self.account_user)
        for language in ("en_US", "es_ES"):
            with self.subTest(language=language):
                model = Move.with_context(lang=language)
                form = model.get_view(self.env.ref("account.view_move_form").id, "form")["arch"]
                invoice_list = model.get_view(self.env.ref("account.view_out_invoice_tree").id, "list")["arch"]
                search = model.get_view(self.env.ref("account.view_account_invoice_filter").id, "search")["arch"]
                self.assertIn('name="action_timbro_check_status"', form)
                for field in (
                    "timbro_operation_status",
                    "timbro_signed_document_status",
                    "timbro_printed_representation_status",
                    "timbro_artifact_archive_status",
                ):
                    self.assertIn(f'name="{field}"', form)
                    self.assertIn(f'name="{field}"', invoice_list)
                for name in ("timbro_pending", "timbro_attention", "timbro_files_pending"):
                    self.assertIn(f'name="{name}"', search)
                if language == "es_ES":
                    self.assertIn("Consultar estado fiscal", form)
                    self.assertIn("Confirmación fiscal pendiente", search)
        visible = self.env["ir.ui.menu"].with_user(self.account_user)._visible_menu_ids(debug=False)
        self.assertNotIn(self.env.ref("l10n_do_timbro.menu_timbro_outbox").id, visible)

    def test_native_fiscal_history_records_transition_once(self):
        move = self._invoice()
        move.action_post()
        self.env.cr.flush()
        Messages = self.env["mail.message"].with_user(self.account_user)
        domain = [("model", "=", "account.move"), ("res_id", "=", move.id), ("message_type", "=", "tracking")]
        initial = Messages.search_count(domain)
        projection = self._projection("op-ready", "accepted", "ready", "ready")
        self._process_projection(projection, move)
        self.env.cr.flush()
        accepted = Messages.search_count(domain)
        self.assertGreater(accepted, initial)
        self._process_projection(projection, move)
        self.env.cr.flush()
        self.assertEqual(Messages.search_count(domain), accepted)
        self.assertEqual(move.timbro_operation_status, "accepted")
        self.assertEqual(move.timbro_artifact_archive_status, "ready")

    def test_nonretryable_poll_error_preserves_accepted_move_and_correction_eligibility(self):
        for number, outcome in enumerate(("accepted", "accepted_with_findings"), start=10):
            with self.subTest(outcome=outcome):
                partner = self.env["res.partner"].create(
                    {
                        "name": f"{outcome} E31 buyer",
                        "vat": "101010101",
                    }
                )
                move = self._invoice(document_type="31", partner=partner)
                operation_id = f"00000000-0000-4000-8000-{number:012d}"
                fiscal_number = f"E31{number:010d}"
                projection = self._projection(operation_id, outcome, "pending", "pending")
                projection["fiscalIdentity"] = {"type": "E31", "eNcf": fiscal_number}
                move, row = self._process_projection(projection, move=move)
                self.assertEqual(row.state, "retry")
                self.assertEqual(move.timbro_operation_status, outcome)
                self.assertEqual(move.timbro_fiscal_number, fiscal_number)
                self.assertEqual(move.timbro_signed_document_status, "pending")

                conflicting_projection = self._projection(operation_id, outcome, "pending", "pending")
                conflicting_projection["fiscalIdentity"] = {
                    "type": "E31",
                    "eNcf": f"E31{number + 1:010d}",
                }
                self._bind_projection(conflicting_projection, json.loads(row.payload_json))
                row.sudo().with_context(timbro_internal_outbox=True).write(
                    {
                        "state": "processing",
                        "lease_token": f"accepted-conflict-poll-{number}",
                    }
                )

                class ConflictingClient:
                    invoices = property(lambda client: client)

                    def __init__(self, projection):
                        self.projection = projection

                    def retrieve(self, returned_operation_id):
                        return self.projection

                with patch.object(type(row), "_client", return_value=ConflictingClient(conflicting_projection)):
                    row._process_claimed()

                row.invalidate_recordset()
                move.invalidate_recordset()
                self.assertEqual(row.state, "blocked")
                self.assertEqual(row.last_error_code, "fiscal_identity_conflict")
                self.assertEqual(move.timbro_operation_status, outcome)
                self.assertEqual(move.timbro_operation_id, operation_id)
                self.assertEqual(move.timbro_fiscal_number, fiscal_number)
                self.assertEqual(move.timbro_accepted_at, "2026-09-11T15:30:00Z")
                self.assertEqual(move.timbro_last_error_code, "fiscal_identity_conflict")
                self.assertTrue(move.timbro_last_attempt_at)
                with self.assertRaisesRegex(UserError, "no se puede cambiar"):
                    move.write({"timbro_payment_type": "2"})

                credit = self._invoice(
                    document_type="34",
                    move_type="out_refund",
                    partner=partner,
                    reversed_entry_id=move.id,
                    timbro_adjustment_reason="Returned goods",
                    timbro_adjustment_correction="correct_amounts",
                )
                credit.action_post()
                credit_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", credit.id)], limit=1)
                credit_request = __import__("json").loads(credit_row.payload_json)
                self.assertEqual(credit_request["originalInvoiceId"], operation_id)

    def test_projection_operation_and_artifact_lifecycle(self):
        pending_move, pending_row = self._process_projection(
            self._projection("op-pending", "accepted", "pending", "pending")
        )
        self.assertEqual(pending_row.state, "retry")
        self.assertEqual(pending_move.timbro_operation_id, "op-pending")

        ready_move, ready_row = self._process_projection(self._projection("op-ready", "accepted", "ready", "ready"))
        self.assertEqual(ready_row.state, "succeeded")
        self.assertFalse(ready_move.timbro_printed_representation_profile_version)
        self.assertEqual(ready_move.timbro_artifact_archive_status, "ready")
        self.assertEqual(
            set(self._fiscal_attachments(ready_move).mapped("timbro_artifact_kind")),
            {"signed_complete_document", "printed_representation"},
        )

        unavailable_move, unavailable_row = self._process_projection(
            self._projection("op-unavailable", "accepted", "ready", "unavailable")
        )
        self.assertEqual(unavailable_row.state, "retry")
        self.assertEqual(unavailable_row.last_error_code, "artifact_unavailable")
        self.assertEqual(unavailable_move.timbro_printed_representation_result_code, "renderer_failed")
        self.assertEqual(unavailable_move.timbro_artifact_archive_status, "action_required")
        self.assertEqual(
            set(self._fiscal_attachments(unavailable_move).mapped("timbro_artifact_kind")),
            {"signed_complete_document"},
        )

    def test_accepted_projection_requires_stable_acceptance_identity(self):
        incomplete = self._projection("op-missing-time", "accepted", "ready", "ready")
        incomplete.pop("acceptedAt")
        move, row = self._process_projection(incomplete)
        self.assertEqual(row.state, "blocked")
        self.assertEqual(row.last_error_code, "fiscal_identity_missing")
        self.assertEqual(move.timbro_operation_status, "blocked")
        self.assertEqual(move.timbro_last_error_code, "fiscal_identity_missing")
        self.assertIn("fecha de aceptación", move.timbro_last_error_message)
        self.assertTrue(move.timbro_last_attempt_at)

        move, row = self._process_projection(self._projection("op-stable-time", "accepted", "ready", "ready"))
        changed = self._projection("op-stable-time", "accepted", "ready", "ready")
        self._bind_projection(changed, json.loads(row.payload_json))
        changed["acceptedAt"] = "2026-09-11T15:31:00Z"
        with self.assertRaisesRegex(TimbroRefusal, "fecha de aceptación"):
            row._apply_projection(changed)

    def test_artifact_attachment_creation_is_idempotent_and_company_scoped(self):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        artifact = testing.invoice_xml_download(b"<signed/>", invoice_id="op-idempotent", file_sha256="a" * 64)
        first = row._create_artifact_attachment(artifact, "op-idempotent", "signed_complete_document")
        second = row._create_artifact_attachment(artifact, "op-idempotent", "signed_complete_document")
        self.assertEqual(first, second)
        self.assertEqual(first.raw.content, b"<signed/>")
        self.assertEqual(
            self.env["ir.attachment"].search_count(
                [
                    ("company_id", "=", self.company.id),
                    ("res_model", "=", "account.move"),
                    ("res_id", "=", move.id),
                    ("timbro_invoice_id", "=", "op-idempotent"),
                ]
            ),
            1,
        )

        changed = testing.invoice_xml_download(
            b"<changed/>", invoice_id=artifact.headers.invoice_id, file_sha256="b" * 64
        )
        with self.assertRaises(TimbroRefusal) as raised:
            row._create_artifact_attachment(
                changed,
                "op-idempotent",
                "signed_complete_document",
            )
        self.assertEqual(raised.exception.code, "artifact_identity_conflict")

    def test_invoice_validation_keeps_field_corrections_in_the_outbox(self):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)]).ensure_one()
        error = testing.api_error(
            422,
            "validation_failed",
            request_id="invoice-request-42",
            problems=({"path": "/items/0/unitPrice", "code": "invalid_decimal", "message": "Use a decimal amount"},),
        )
        row._write_error(error, blocked=True)
        self.assertEqual(row.state, "blocked")
        self.assertEqual(row.last_error_code, "validation_failed")
        self.assertIn("Timbro rechazó estos campos (validation_failed): /items/0/unitPrice", row.last_error_message)
        self.assertIn("Referencia para soporte: invoice-request-42.", row.last_error_message)
        self.assertNotIn("Use a decimal amount", row.last_error_message)
        self.assertEqual(move.timbro_operation_status, "blocked")
        self.assertEqual(move.timbro_last_error_message, row.last_error_message)

    def test_partial_artifact_retry_reuses_archived_sibling(self):
        move, row = self._process_projection(self._projection("op-partial", "accepted", "ready", "pending"))
        self.assertEqual(row.state, "retry")
        self.assertEqual(
            set(self._fiscal_attachments(move).mapped("timbro_artifact_kind")),
            {"signed_complete_document"},
        )
        complete = self._projection("op-partial", "accepted", "ready", "ready")
        self._bind_projection(complete, json.loads(row.payload_json))
        row.sudo().with_context(timbro_internal_outbox=True).write(
            {
                "state": "processing",
                "lease_token": "partial-retry-token",
            }
        )
        calls = []

        class FakeClient:
            invoices = property(lambda client: client)

            def retrieve(self, operation_id):
                return complete

            def download_xml(self, operation_id):

                return self.download(operation_id, "xml")

            def download_pdf(self, operation_id):

                return self.download(operation_id, "pdf")

            def download(self, operation_id, kind):
                calls.append(kind)
                return testing.invoice_pdf_download(
                    b"%PDF-1.7", invoice_id=operation_id, file_sha256="b" * 64, pdf_sha256="b" * 64
                )

        with patch.object(type(row), "_client", return_value=FakeClient()):
            row._process_claimed()
        move.invalidate_recordset()
        row.invalidate_recordset()
        self.assertEqual(calls, ["pdf"])
        self.assertEqual(row.state, "succeeded")
        self.assertEqual(
            set(self._fiscal_attachments(move).mapped("timbro_artifact_kind")),
            {"signed_complete_document", "printed_representation"},
        )

    def test_remote_artifact_identity_conflict_is_actionable_and_does_not_attach(self):
        first_move = self._invoice()
        first_move.action_post()
        first_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", first_move.id)], limit=1)
        shared = testing.invoice_xml_download(b"<signed/>", invoice_id="shared-invoice", file_sha256="a" * 64)
        first_row._create_artifact_attachment(shared, "op-first", "signed_complete_document")

        second_move = self._invoice()
        second_move.action_post()
        second_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", second_move.id)], limit=1)
        projection = self._projection("op-second", "accepted", "ready", "pending")
        self._bind_projection(projection, json.loads(second_row.payload_json))
        second_row.sudo().with_context(timbro_internal_outbox=True).write(
            {
                "state": "processing",
                "lease_token": "conflict-token",
            }
        )

        class FakeClient:
            invoices = property(lambda client: client)

            def issue(self, payload):
                return projection

            create = issue

            def retrieve(self, operation_id):
                return projection

            def find_invoice(self, invoice_reference):
                return None

            def download_xml(self, operation_id):

                return self.download(operation_id, "xml")

            def download_pdf(self, operation_id):

                return self.download(operation_id, "pdf")

            def download(self, operation_id, kind):
                return shared

        with patch.object(type(second_row), "_client", return_value=FakeClient()):
            second_row._process_claimed()
        second_row.invalidate_recordset()
        second_move.invalidate_recordset()
        self.assertEqual(second_row.state, "blocked")
        self.assertEqual(second_row.last_error_code, "artifact_identity_conflict")
        self.assertEqual(second_move.timbro_artifact_archive_status, "action_required")
        self.assertFalse(self._fiscal_attachments(second_move))
        self.assertEqual(second_move.timbro_operation_id, "op-second")

    def test_ordinary_attachment_cannot_gain_timbro_provenance(self):
        attachment = self.env["ir.attachment"].create(
            {
                "name": "ordinary.txt",
                "type": "binary",
                "raw": b"ordinary",
                "mimetype": "text/plain",
                "company_id": self.company.id,
            }
        )
        with self.assertRaises(AccessError):
            attachment.write(
                {
                    "timbro_artifact_id": "forged-artifact",
                    "timbro_artifact_kind": "signed_complete_document",
                    "timbro_artifact_sha256": "a" * 64,
                    "timbro_operation_id": "forged-operation",
                }
            )
        attachment.invalidate_recordset()
        self.assertFalse(attachment.timbro_artifact_id)

    def test_saved_artifact_accepts_only_preview_thumbnail(self):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        saved = row._create_artifact_attachment(
            testing.invoice_pdf_download(
                b"%PDF-1.4 artifact", invoice_id="op-thumbnail", file_sha256="c" * 64, pdf_sha256="c" * 64
            ),
            "op-thumbnail",
            "printed_representation",
        )
        # The connector returns the record under its internal artifact context; ordinary callers never carry it.
        attachment = self.env["ir.attachment"].browse(saved.id)
        saved_name = attachment.name
        attachment.with_user(self.account_user).sudo().write({"thumbnail": _PNG_PIXEL})
        self.assertTrue(attachment.has_thumbnail)
        with self.assertRaisesRegex(AccessError, "no se puede cambiar"):
            attachment.sudo().write({"thumbnail": _PNG_PIXEL, "name": "renamed.pdf"})
        with self.assertRaisesRegex(AccessError, "no se puede cambiar"):
            attachment.sudo().write({"raw": BinaryBytes(b"%PDF-1.4 forged")})
        with self.assertRaisesRegex(AccessError, "no se puede borrar"):
            attachment.sudo().unlink()
        attachment.invalidate_recordset()
        self.assertEqual(attachment.raw.content, b"%PDF-1.4 artifact")
        self.assertEqual(attachment.name, saved_name)

    def test_accountant_cannot_forge_projection_on_create(self):
        Move = self.env["account.move"].with_user(self.account_user)
        values = {
            "move_type": "out_invoice",
            "company_id": self.company.id,
            "currency_id": self.dop.id,
            "journal_id": self.journal.id,
            "partner_id": self.env["res.partner"].create({"name": "Forged projection"}).id,
        }
        forged = dict(
            values,
            timbro_operation_status="accepted",
            timbro_operation_id="op_forged",
            timbro_fiscal_number="E320000000099",
        )
        with self.assertRaises(AccessError):
            Move.create(dict(forged))
        with self.assertRaises(AccessError):
            Move.with_context(is_statement_line=True).create(dict(forged))
        with self.assertRaises(AccessError):
            Move.with_context(
                default_timbro_operation_status="accepted",
                default_timbro_fiscal_number="E320000000098",
            ).create(dict(values))
        move = Move.create(dict(values, timbro_operation_status="not_queued"))
        self.assertEqual(move.timbro_operation_status, "not_queued")

    def test_attachment_and_line_links_refuse_context_defaults(self):
        with self.assertRaises(AccessError):
            self.env["ir.attachment"].with_context(default_timbro_artifact_id="forged-artifact").create(
                {
                    "name": "forged.xml",
                    "raw": b"<forged/>",
                    "company_id": self.company.id,
                }
            )
        with self.assertRaises(AccessError):
            self._invoice().invoice_line_ids.with_context(
                default_timbro_received_document_line_id=1,
            ).create({"name": "forged"})

    def test_concurrent_artifact_identity_conflict_is_actionable(self):
        first_move = self._invoice()
        first_move.action_post()
        first_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", first_move.id)], limit=1)
        artifact = testing.invoice_xml_download(b"<signed/>", invoice_id="op-first", file_sha256="c" * 64)
        first_row._create_artifact_attachment(artifact, "op-first", "signed_complete_document")

        second_move = self._invoice()
        second_move.action_post()
        second_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", second_move.id)], limit=1)
        Attachment = self.env["ir.attachment"].sudo()
        identity_domain = [
            ("company_id", "=", self.company.id),
            ("timbro_invoice_id", "=", artifact.headers.invoice_id),
            ("timbro_artifact_kind", "=", "signed_complete_document"),
        ]
        real_search = Attachment.search
        identity_searches = 0

        def search(domain, *args, **kwargs):
            nonlocal identity_searches
            if domain == identity_domain:
                identity_searches += 1
                if identity_searches == 1:
                    return Attachment.browse()
            return real_search(domain, *args, **kwargs)

        with (
            patch.object(type(Attachment), "search", side_effect=search),
            patch.object(type(Attachment), "create", side_effect=IntegrityError("concurrent identity insert")),
        ):
            with self.assertRaises(TimbroRefusal) as raised:
                second_row._create_artifact_attachment(artifact, "op-second", "signed_complete_document")
        self.assertEqual(raised.exception.code, "artifact_identity_conflict")
        self.assertGreaterEqual(identity_searches, 2)
        self.assertFalse(self._fiscal_attachments(second_move))

    def test_stale_projection_cannot_overwrite_newer_lease(self):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        projection = self._projection("op-stale", "accepted", "ready", "ready")
        self._bind_projection(projection, json.loads(row.payload_json))
        row.sudo().with_context(timbro_internal_outbox=True).write({"state": "processing", "lease_token": "old-token"})
        self.env.flush_all()
        old_token = row.lease_token
        self.env.cr.execute(f"UPDATE {row._table} SET lease_token = %s WHERE id = %s", ("new-token", row.id))

        class FakeClient:
            invoices = property(lambda client: client)

            def issue(self, payload):
                return projection

            create = issue

            def retrieve(self, operation_id):
                return projection

            def find_invoice(self, invoice_reference):
                return None

        with patch.object(type(row), "_client", return_value=FakeClient()):
            row._process_claimed()
        move.invalidate_recordset()
        row.invalidate_recordset()
        self.env.cr.execute(f"SELECT lease_token, state FROM {row._table} WHERE id = %s", (row.id,))
        lease_token, state = self.env.cr.fetchone()
        self.assertEqual(lease_token, "new-token")
        self.assertEqual(state, "processing")
        self.assertEqual(move.timbro_operation_status, "queued")
        self.assertEqual(old_token, "old-token")

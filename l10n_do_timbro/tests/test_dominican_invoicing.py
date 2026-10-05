import json
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError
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

    def _drain(self):
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

    def test_connect_stores_the_billing_key_out_of_reach_of_invoice_users(self):
        self.assertEqual(self.company.timbro_setup_state, "ready")
        self.assertEqual(self.company.sudo().timbro_billing_key, BILLING_KEY)
        with self.assertRaises(AccessError):
            self.company.with_user(self.invoice_user).read(["timbro_billing_key"])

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

    def test_taxable_sale_sends_net_prices_whose_itbis_matches_odoo(self):
        move = self._sale([("Queso", 45.99, self.tax), ("Pan", 8.75, self.tax)])
        move.action_post()
        wire = self._wire(move)
        self.assertEqual([item["unitPrice"] for item in wire["items"]], ["45.9900", "8.7500"])
        self.assertTrue(all(item["tax"] == {"kind": "itbis_18", "included": False} for item in wire["items"]))
        self.assertEqual(wire["expectedTotals"]["tax"], "9.85")
        self.assertAlmostEqual(move.amount_tax, 9.85, places=2)
        self.assertAlmostEqual(move.amount_total, 64.59, places=2)

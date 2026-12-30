# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import json
import re
from contextlib import contextmanager
from datetime import date
from unittest.mock import patch

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from freezegun import freeze_time
from odoo import Command
from odoo.addons.l10n_do_timbro.mapping import MappingError, build_issue_request
from odoo.addons.timbro.tests.common import routed_to
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import BinaryBytes
from timbro_sdk import IntegrationCredential, Timbro, TimbroError, UnprocessableEntityError

from .common import FakeTimbro, business, connect_signed_in, dominican_company, problem


class FakeContingencyTimbro(FakeTimbro):
    """Extend FakeTimbro to capture POST /v1/invoices/contingency-replacements."""

    def __init__(self):
        super().__init__()
        self.ordinary_created = []
        self.contingency_created = []
        self.contingency_refusal = None

    def __call__(self, request):
        if request.method == "POST" and request.url.path == "/v1/invoices":
            if refused := self.authorized(request):
                return refused
            self.ordinary_created.append(json.loads(request.content))
            return super().__call__(request)
        if request.method == "POST" and request.url.path == "/v1/invoices/contingency-replacements":
            if refused := self.authorized(request):
                return refused
            if self.contingency_refusal is not None:
                return self.contingency_refusal
            payload = json.loads(request.content)
            self.contingency_created.append(payload)
            return self._accept(payload, self.rnc_of(request))
        return super().__call__(request)


@contextmanager
def fake_contingency_timbro():
    with routed_to(FakeContingencyTimbro()) as timbro:
        yield timbro


def _base_snapshot(doc_type, **overrides):
    snap = {
        "source_id": f"odoo:db:1:account.move:{doc_type}",
        "source_version": "v1",
        "document_type": doc_type,
        "currency": "DOP",
        "amount_untaxed": "100.00",
        "amount_tax": "18.00",
        "amount_total": "118.00",
        "amount_non_billable": "0.00",
        "income_type": "01",
        "payment_type": "1",
        "lines": [
            {
                "source_line_id": "1",
                "description": "Servicio",
                "quantity": "1.00",
                "unit_price": "100.0000",
                "tax_treatment": "itbis_18",
                "measurement_unit": "43",
                "item_kind": "service",
            }
        ],
    }
    snap.update(overrides)
    return snap


@tagged("post_install", "-at_install")
class TimbroContingencyReplacementTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env, cls.company, cls.journal, cls.tax = dominican_company(cls.env)
        cls.buyer = cls.env["res.partner"].create(
            {
                "name": "Cliente Contingencia SRL",
                "vat": "101010101",
                "country_id": cls.env.ref("base.do").id,
                "email": "cliente@example.do",
            }
        )
        cls.b01 = cls.env.ref("l10n_do_fiscal.b01_ncf")
        cls.b04 = cls.env.ref("l10n_do_fiscal.b04_ncf")
        cls.e31 = cls.env.ref("l10n_do.ecf_31")
        cls.e34 = cls.env.ref("l10n_do.ecf_34")
        for doc_type in (cls.b01, cls.b04):
            auth = cls.env["l10n_do_fiscal.ncf.authorization"].create(
                {
                    "company_id": cls.company.id,
                    "document_type_id": doc_type.id,
                    "sequence_start": 1,
                    "sequence_end": 50,
                    "authorized_on": "2026-01-01",
                    "valid_through": "2027-12-31",
                    "authority_reference": f"DGII-{doc_type.doc_code_prefix}",
                    "evidence_file": BinaryBytes(b"%PDF-1.4", filename="grant.pdf"),
                }
            )
            auth.action_activate()

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_contingency_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        connect_signed_in(self.company)

    def _drain(self):
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

    def _post_contingency_b01(self, invoice_date=date(2026, 10, 1)):
        self.company.l10n_do_fiscal_ecf_only_from = min(date(2026, 9, 1), invoice_date)
        contingency = self.env["l10n_do_fiscal.contingency"].create(
            {
                "company_id": self.company.id,
                "contingency_type": "b_series_15d",
                "date_start": invoice_date,
                "authority_reference": f"OFV-CONT-{invoice_date.isoformat()}",
            }
        )
        with freeze_time(f"{invoice_date.isoformat()} 16:00:00"):
            move = self.env["account.move"].create(
                {
                    "move_type": "out_invoice",
                    "journal_id": self.journal.id,
                    "partner_id": self.buyer.id,
                    "invoice_date": invoice_date,
                    "l10n_latam_document_type_id": self.b01.id,
                    "invoice_line_ids": [
                        Command.create({"name": "Servicio", "quantity": 1, "price_unit": 100, "tax_ids": self.tax.ids})
                    ],
                }
            )
            move.action_post()
        self.assertEqual(move.l10n_do_contingency_id, contingency)
        self.assertEqual(move.l10n_do_contingency_replacement_state, "pending")
        return contingency, move

    def _draft_e_move(self, doc_type, move_type="out_invoice", partner=None, invoice_date=date(2026, 10, 2)):
        return self.env["account.move"].create(
            {
                "move_type": move_type,
                "journal_id": self.journal.id,
                "partner_id": (partner or self.buyer).id,
                "invoice_date": invoice_date,
                "l10n_latam_document_type_id": doc_type.id,
                "invoice_line_ids": [
                    Command.create({"name": "Servicio", "quantity": 1, "price_unit": 100, "tax_ids": self.tax.ids})
                ],
            }
        )

    def test_mapping_supports_all_code_4_twins_and_rejects_mismatches(self):
        dom = {"identity_kind": "domestic", "tax_id": "101010101", "legal_name": "Buyer"}
        foreign = {"identity_kind": "foreign", "foreign_identifier": "P1", "legal_name": "Foreign"}
        non_note_twins = [
            ("31", "B0100000001", {"buyer": dom}),
            ("32", "B0200000001", {"buyer": {"identity_kind": "anonymous"}}),
            (
                "44",
                "B1400000001",
                {
                    "buyer": dom,
                    "amount_tax": "0.00",
                    "amount_total": "100.00",
                    "special_regime_basis": {"basis_kind": "special_law", "authority_reference": "Ley 8-90"},
                    "lines": [
                        {
                            "source_line_id": "1",
                            "description": "Servicio",
                            "quantity": "1.00",
                            "unit_price": "100.0000",
                            "tax_treatment": "exempt",
                            "measurement_unit": "43",
                            "item_kind": "service",
                        }
                    ],
                },
            ),
            (
                "45",
                "B1500000001",
                {
                    "buyer": dom,
                    "government_entity_kind": "central_government",
                    "government_authority_reference": "DIGECOG-1",
                },
            ),
            (
                "46",
                "B1600000001",
                {
                    "buyer": foreign,
                    "amount_tax": "0.00",
                    "amount_total": "100.00",
                    "export_eligibility": {"exporter_kind": "national_exporter", "authority_reference": "EXP-1"},
                    "lines": [
                        {
                            "source_line_id": "1",
                            "description": "Bien",
                            "quantity": "1.00",
                            "unit_price": "100.0000",
                            "tax_treatment": "zero_rated",
                            "measurement_unit": "43",
                            "item_kind": "good",
                        }
                    ],
                },
            ),
        ]
        for code, b_ncf, extra in non_note_twins:
            with self.subTest(code=code):
                snap = _base_snapshot(
                    code,
                    contingency_replacement={
                        "fiscal_number": b_ncf,
                        "issued_on": date(2026, 10, 1),
                        "issuer_tax_id": "131793916",
                        "environment": "production",
                        "source_reference": "odoo:account.move:77",
                    },
                    **extra,
                )
                req = build_issue_request(snap)
                self.assertEqual(
                    req["referenceInformation"],
                    {
                        "attribution": {
                            "kind": "external_document",
                            "issuerTaxId": "131793916",
                            "environment": "production",
                            "sourceReference": "odoo:account.move:77",
                        },
                        "fiscalNumber": b_ncf,
                        "issuedOn": "2026-10-01",
                        "modificationCode": "4",
                    },
                )

        # Notes E33 / E34 use modificationCode 4 with externalOriginal and no originalInvoiceId.
        for code, b_ncf in (("33", "B0300000001"), ("34", "B0400000001")):
            with self.subTest(note=code):
                req = build_issue_request(
                    _base_snapshot(
                        code,
                        buyer=dom,
                        external_original={"fiscal_number": b_ncf, "issued_on": date(2026, 10, 1)},
                        adjustment_correction="contingency_replacement",
                        adjustment_reason="Reemplazo de comprobante emitido en contingencia",
                    )
                )
                self.assertEqual(req["modificationCode"], "4")
                self.assertEqual(
                    req["externalOriginal"]["fiscalNumber"],
                    b_ncf,
                )
                self.assertEqual(req["externalOriginal"]["issuedOn"], "2026-10-01")
                self.assertNotIn("originalInvoiceId", req)
                self.assertNotIn("referenceInformation", req)

        # Wrong twin prefix rejected for both non-note and note documents.
        with self.assertRaises(MappingError) as exc:
            build_issue_request(
                _base_snapshot(
                    "31",
                    buyer=dom,
                    contingency_replacement={
                        "fiscal_number": "B0200000001",
                        "issued_on": date(2026, 10, 1),
                        "issuer_tax_id": "131793916",
                        "environment": "sandbox",
                        "source_reference": "odoo:account.move:1",
                    },
                )
            )
        self.assertEqual(exc.exception.code, "contingency_prefix_mismatch")

        with self.assertRaises(MappingError) as exc:
            build_issue_request(
                _base_snapshot(
                    "34",
                    buyer=dom,
                    affected_invoice_id="00000000-0000-4000-8000-000000000001",
                    external_original={"fiscal_number": "B0400000001", "issued_on": date(2026, 10, 1)},
                    adjustment_correction="contingency_replacement",
                    adjustment_reason="Reemplazo de comprobante emitido en contingencia",
                )
            )
        self.assertEqual(exc.exception.code, "contingency_original_invoice_forbidden")

        with self.assertRaises(MappingError) as exc:
            build_issue_request(
                _base_snapshot(
                    "34",
                    buyer=dom,
                    external_original={"fiscal_number": "B0300000001", "issued_on": date(2026, 10, 1)},
                    adjustment_correction="contingency_replacement",
                    adjustment_reason="Reemplazo de comprobante emitido en contingencia",
                )
            )
        self.assertEqual(exc.exception.code, "contingency_prefix_mismatch")

    def test_pinned_sdk_client_request_sends_auth_json_and_maps_errors(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        cred = IntegrationCredential(client_id="client_test", private_key=key, mode="test")
        seen = []

        def handler(request):
            raw = request.content.decode() if request.content else ""
            body = json.loads(raw) if request.headers.get("content-type", "").startswith("application/json") else raw
            seen.append((request.method, request.url.path, dict(request.headers), body))
            if request.url.path == "/.well-known/oauth-authorization-server":
                return httpx.Response(
                    200,
                    json={"issuer": "https://api.timbro.do", "token_endpoint": "https://api.timbro.do/v1/oauth/token"},
                )
            if request.url.path == "/v1/oauth/token":
                return httpx.Response(
                    200,
                    json={
                        "access_token": "tok_xyz",
                        "token_type": "Bearer",
                        "expires_in": 300,
                        "scope": "invoices:test",
                    },
                )
            if request.url.path == "/v1/invoices/contingency-replacements":
                if isinstance(body, dict) and body.get("fail"):
                    return httpx.Response(
                        422,
                        json={
                            "code": "validation_failed",
                            "title": "Invalid",
                            "errors": [{"path": "/referenceInformation", "code": "invalid", "message": "bad"}],
                        },
                    )
                return httpx.Response(201, json={"id": "00000000-0000-4000-8000-000000000099", "status": "accepted"})
            return httpx.Response(404, json={"code": "not_found"})

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        client = Timbro(credential=cred, http_client=http_client, base_url="https://api.timbro.do", max_retries=0)
        payload = {"type": "E31", "referenceInformation": {"modificationCode": "4"}}
        response = client.request("POST", "/v1/invoices/contingency-replacements", body=payload)
        self.assertEqual(response, {"id": "00000000-0000-4000-8000-000000000099", "status": "accepted"})
        method, path, headers, sent = seen[-1]
        self.assertEqual((method, path, sent), ("POST", "/v1/invoices/contingency-replacements", payload))
        self.assertEqual(headers.get("authorization"), "Bearer tok_xyz")
        self.assertEqual(headers.get("content-type"), "application/json")

        with self.assertRaises(UnprocessableEntityError) as err:
            client.request("POST", "/v1/invoices/contingency-replacements", body={"fail": True})
        self.assertIsInstance(err.exception, TimbroError)
        self.assertEqual(err.exception.code, "validation_failed")
        self.assertFalse(err.exception.retryable)

    def test_end_to_end_live_code_4_replacement_links_on_accept_and_blocks_buyer_delivery(self):
        self.timbro.businesses[self.company.vat] = business(rnc=self.company.vat, live={})
        self.company._timbro_switch_to_live()
        # UTC 01:30 on Oct 2 is 21:30 on Oct 1 in America/Santo_Domingo.
        self.timbro.invoice_overrides = {"acceptedAt": "2026-10-02T01:30:00Z"}

        contingency, orig_b01 = self._post_contingency_b01(date(2026, 10, 1))
        repl_e31 = self._draft_e_move(self.e31, invoice_date=date(2026, 10, 2))
        orig_b01._l10n_do_fiscal_register_pending_contingency_replacement(repl_e31)
        self.assertTrue(repl_e31._timbro_is_contingency_replacement())

        repl_e31.action_post()
        self._drain()

        # Sent to contingency-replacements endpoint, never /v1/invoices, with production environment on initial enqueue.
        self.assertEqual(self.timbro.ordinary_created, [])
        self.assertEqual(len(self.timbro.contingency_created), 1)
        sent = self.timbro.contingency_created[0]
        self.assertEqual(sent["type"], "E31")
        self.assertEqual(
            sent["referenceInformation"],
            {
                "attribution": {
                    "kind": "external_document",
                    "issuerTaxId": re.sub(r"\D", "", self.company.vat),
                    "environment": "production",
                    "sourceReference": f"odoo:account.move:{orig_b01.id}",
                },
                "fiscalNumber": orig_b01._l10n_do_get_ncf(),
                "issuedOn": "2026-10-01",
                "modificationCode": "4",
            },
        )
        # Acceptance auto-linked origin pending -> accepted with Dominican-timezone date (2026-10-01).
        self.assertEqual(orig_b01.l10n_do_contingency_replacement_state, "accepted")
        self.assertEqual(orig_b01.l10n_do_contingency_replacement_ecf_id, repl_e31)
        self.assertEqual(orig_b01.l10n_do_contingency_replacement_ncf, repl_e31.timbro_fiscal_number)
        self.assertEqual(orig_b01.l10n_do_contingency_replacement_accepted_on, date(2026, 10, 1))
        self.assertEqual(contingency.pending_replacement_count, 0)

        # Offset entry keeps GL at exact 1x while leaving the Timbro payload untouched.
        offset = repl_e31.l10n_do_contingency_offset_move_id
        self.assertTrue(offset)
        self.assertEqual(offset.state, "posted")
        self.assertEqual(repl_e31.payment_state, "paid")
        self.assertEqual(
            sent["expectedTotals"], {"net": "100.00", "tax": "18.00", "total": "118.00", "nonBillable": "0.00"}
        )
        tax_account_ids = set(orig_b01.line_ids.filtered("tax_line_id").account_id.ids)
        gl_lines = (orig_b01 | repl_e31 | offset).line_ids.filtered(
            lambda line: line.display_type not in ("line_section", "line_note")
        )
        self.assertAlmostEqual(
            sum(line.balance for line in gl_lines if line.account_id.account_type == "asset_receivable"),
            118.0,
            places=2,
        )
        self.assertAlmostEqual(
            sum(line.balance for line in gl_lines if line.account_id.account_type == "income"), -100.0, places=2
        )
        self.assertAlmostEqual(
            sum(line.balance for line in gl_lines if line.account_id.id in tax_account_ids), -18.0, places=2
        )

        # Accepted replacement cannot be reset to draft or cancelled (via action or direct write).
        with self.assertRaisesRegex(UserError, "Cannot reset or cancel"):
            repl_e31.button_draft()
        with self.assertRaisesRegex(UserError, "Cannot reset or cancel"):
            repl_e31.button_cancel()
        for bad_state in ("draft", "cancel"):
            with self.assertRaisesRegex(UserError, "document actions"):
                repl_e31.write({"state": bad_state})
        self.assertEqual(repl_e31.state, "posted")
        self.assertEqual(offset.state, "posted")

        # Buyer delivery is strictly blocked across blocker, _timbro_deliver, and account.move.send.
        blocker = repl_e31._timbro_fiscal_delivery_blocker()
        self.assertIn("DGII only", blocker)
        with self.assertRaisesRegex(UserError, "DGII only"):
            repl_e31._timbro_deliver("cliente@example.do")
        self.assertEqual(self.timbro.deliveries, {})

        alerts = self.env["account.move.send"]._get_alerts(
            repl_e31, {repl_e31: {"sending_methods": ["timbro"], "invoice_edi_format": False}}
        )
        self.assertIn(f"timbro_fiscal_delivery_{repl_e31.id}", alerts)
        self.assertFalse(repl_e31._is_ready_to_be_sent())
        with self.assertRaisesRegex(UserError, "DGII only"):
            self.env["account.move.send"]._check_sending_data(repl_e31, sending_methods=["timbro"])
        self.company.timbro_ecf_sender = "odoo"
        with self.assertRaisesRegex(UserError, "DGII only"):
            self.env["account.move.send"]._check_sending_data(repl_e31, sending_methods=["email"])
        with self.assertRaisesRegex(UserError, "DGII only"):
            repl_e31._get_invoice_legal_documents_all()

    def test_superseded_replacement_blocked_in_snapshot_retry_outbox_and_accepted(self):
        self.timbro.businesses[self.company.vat] = business(rnc=self.company.vat, live={})
        self.company._timbro_switch_to_live()
        _cont, orig_b01 = self._post_contingency_b01(date(2026, 10, 5))
        first_e31 = self._draft_e_move(self.e31, invoice_date=date(2026, 10, 6))
        orig_b01._l10n_do_fiscal_register_pending_contingency_replacement(first_e31)
        first_e31.action_post()
        outbox_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", first_e31.id)])
        self.assertTrue(outbox_row)

        # Simulate first_e31 rejected with existing diagnostics and superseded by second_e31 before outbox drains.
        last_attempt = "2026-10-06 14:20:00"
        first_e31.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_invoice_status": "authority_rejected",
                "timbro_last_error_code": "dgii_rejected_code",
                "timbro_last_error_message": "Original DGII rejection reason",
                "timbro_last_attempt_at": last_attempt,
            }
        )
        second_e31 = self._draft_e_move(self.e31, invoice_date=date(2026, 10, 7))
        orig_b01._l10n_do_fiscal_register_pending_contingency_replacement(second_e31)

        with self.assertRaises(MappingError) as exc:
            first_e31._timbro_snapshot()
        self.assertEqual(exc.exception.code, "contingency_replacement_superseded")
        with self.assertRaisesRegex(UserError, "superseded"):
            first_e31.action_timbro_retry()
        with self.assertRaisesRegex(UserError, "superseded"):
            first_e31._timbro_accepted()

        # Outbox blocks the superseded row without submitting or clobbering status or diagnostics.
        outbox_row.sudo()._process_claimed()
        self.assertEqual(outbox_row.state, "blocked")
        self.assertEqual(outbox_row.last_error_code, "contingency_replacement_superseded")
        self.assertEqual(first_e31.timbro_invoice_status, "authority_rejected")
        self.assertEqual(first_e31.timbro_last_error_code, "dgii_rejected_code")
        self.assertEqual(first_e31.timbro_last_error_message, "Original DGII rejection reason")
        self.assertEqual(str(first_e31.timbro_last_attempt_at), last_attempt)
        self.assertEqual(self.timbro.contingency_created, [])

        # Cancelling the superseded move tears down its GL offset entry cleanly.
        first_offset = first_e31.l10n_do_contingency_offset_move_id
        self.assertEqual(first_offset.state, "posted")
        first_e31.button_cancel()
        self.assertEqual(first_offset.state, "cancel")
        self.assertFalse(first_e31.l10n_do_contingency_offset_move_id)

    def test_draft_cancel_guards_cancelled_outbox_and_cross_month_reissue_lock(self):
        self.timbro.businesses[self.company.vat] = business(rnc=self.company.vat, live={})
        self.company._timbro_switch_to_live()
        _cont, orig_b01 = self._post_contingency_b01(date(2026, 10, 1))
        repl = self._draft_e_move(self.e31, invoice_date=date(2026, 10, 2))
        orig_b01._l10n_do_fiscal_register_pending_contingency_replacement(repl)
        repl.action_post()
        outbox_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", repl.id)])

        # In-flight statuses and blocked with invoice_id/e-NCF block draft and cancel.
        for status in ("queued", "processing", "outcome_unknown", "intervention_required"):
            repl.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
                {"timbro_invoice_status": status, "timbro_invoice_id": False, "timbro_fiscal_number": False}
            )
            with self.subTest(status=status):
                with self.assertRaisesRegex(UserError, "Cannot reset or cancel"):
                    repl.button_draft()
                with self.assertRaisesRegex(UserError, "Cannot reset or cancel"):
                    repl.button_cancel()
        repl.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {"timbro_invoice_status": "blocked", "timbro_invoice_id": "inv-123"}
        )
        with self.assertRaisesRegex(UserError, "already has a Timbro invoice"):
            repl.button_cancel()

        # Direct state writes to draft or cancel are refused while queued too.
        for bad_state in ("draft", "cancel"):
            with self.assertRaisesRegex(UserError, "document actions"):
                repl.write({"state": bad_state})
        self.assertEqual(repl.state, "posted")
        self.assertEqual(repl.l10n_do_contingency_offset_move_id.state, "posted")

        # Queued replacement forced cancelled before drain is NOT submitted and keeps status and diagnostics.
        queued_attempt = "2026-10-02 12:00:00"
        repl.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_invoice_status": "queued",
                "timbro_invoice_id": False,
                "timbro_fiscal_number": False,
                "timbro_last_error_code": "prior_code",
                "timbro_last_error_message": "Prior diagnostic message",
                "timbro_last_attempt_at": queued_attempt,
            }
        )
        self.env.cr.execute("UPDATE account_move SET state = 'cancel' WHERE id = %s", [repl.id])
        repl.invalidate_recordset(["state"])
        outbox_row.sudo()._process_claimed()
        self.assertEqual(outbox_row.state, "blocked")
        self.assertEqual(outbox_row.last_error_code, "contingency_replacement_cancelled")
        self.assertEqual(repl.timbro_invoice_status, "queued")
        self.assertEqual(repl.timbro_last_error_code, "prior_code")
        self.assertEqual(repl.timbro_last_error_message, "Prior diagnostic message")
        self.assertEqual(str(repl.timbro_last_attempt_at), queued_attempt)
        self.assertEqual(self.timbro.contingency_created, [])

        # Refused 422 blocked move without fiscal number/invoice ID remains cancellable.
        _cont2, orig_2 = self._post_contingency_b01(date(2026, 10, 4))
        refused = self._draft_e_move(self.e31, invoice_date=date(2026, 10, 5))
        orig_2._l10n_do_fiscal_register_pending_contingency_replacement(refused)
        refused.action_post()
        refused.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {"timbro_invoice_status": "blocked", "timbro_invoice_id": False, "timbro_fiscal_number": False}
        )
        refused_offset = refused.l10n_do_contingency_offset_move_id
        refused.button_cancel()
        self.assertEqual(refused.state, "cancel")
        self.assertEqual(refused_offset.state, "cancel")

        # Cross-month lock / filed 607 or IT-1 skips auto-reissue and raises on explicit reissue.
        _cont3, orig_3 = self._post_contingency_b01(date(2026, 11, 1))
        closed_rep = self._draft_e_move(self.e31, invoice_date=date(2026, 11, 2))
        orig_3._l10n_do_fiscal_register_pending_contingency_replacement(closed_rep)
        closed_rep.action_post()
        closed_rep.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_invoice_status": "closed",
                "timbro_invoice_id": "00000000-0000-4000-8000-000000000777",
                "timbro_fiscal_number": "E310000000777",
            }
        )
        self.company.tax_lock_date = date(2026, 11, 30)
        try:
            closed_rep._timbro_reissue_closed("00000000-0000-4000-8000-000000000777", automatic=True)
            self.assertEqual(closed_rep.timbro_invoice_status, "closed")
            self.assertEqual(closed_rep.timbro_source_version, "v1")
            with self.assertRaisesRegex(UserError, "locked"):
                closed_rep._timbro_reissue_closed("00000000-0000-4000-8000-000000000777")
        finally:
            self.company.tax_lock_date = False

        if "l10n_do_dgii_reports.declaration" in self.env:
            decl = self.env["l10n_do_dgii_reports.declaration"].create(
                {
                    "company_id": self.company.id,
                    "period_year": 2026,
                    "period_month": "11",
                    "declaration_type": "it1",
                }
            )
            self.env.cr.execute("UPDATE l10n_do_dgii_reports_declaration SET state = 'filed' WHERE id = %s", [decl.id])
            decl.invalidate_recordset(["state"])
            closed_rep._timbro_reissue_closed("00000000-0000-4000-8000-000000000777", automatic=True)
            self.assertEqual(closed_rep.timbro_invoice_status, "closed")
            self.assertEqual(closed_rep.timbro_source_version, "v1")
            with self.assertRaisesRegex(UserError, "already filed"):
                closed_rep._timbro_reissue_closed("00000000-0000-4000-8000-000000000777")

    def test_code_4_note_replacement_b04_to_e34_and_snapshot_guards(self):
        self.timbro.businesses[self.company.vat] = business(rnc=self.company.vat, live={})
        self.company._timbro_switch_to_live()

        _cont, orig_b01 = self._post_contingency_b01(date(2026, 10, 1))
        with freeze_time("2026-10-01 16:00:00"):
            orig_b04 = self.env["account.move"].create(
                {
                    "move_type": "out_refund",
                    "journal_id": self.journal.id,
                    "partner_id": self.buyer.id,
                    "invoice_date": date(2026, 10, 1),
                    "reversed_entry_id": orig_b01.id,
                    "l10n_latam_document_type_id": self.b04.id,
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "Devolución", "quantity": 1, "price_unit": 100, "tax_ids": self.tax.ids}
                        )
                    ],
                }
            )
            orig_b04.action_post()

        repl_e34 = self._draft_e_move(self.e34, move_type="out_refund", invoice_date=date(2026, 10, 2))
        orig_b04._l10n_do_fiscal_register_pending_contingency_replacement(repl_e34)
        repl_e34.action_post()
        self._drain()

        self.assertEqual(len(self.timbro.contingency_created), 1)
        sent = self.timbro.contingency_created[0]
        self.assertEqual(sent["type"], "E34")
        self.assertEqual(sent["modificationCode"], "4")
        self.assertNotIn("originalInvoiceId", sent)
        self.assertEqual(
            sent["externalOriginal"]["fiscalNumber"],
            orig_b04._l10n_do_get_ncf(),
        )
        self.assertEqual(sent["externalOriginal"]["issuedOn"], "2026-10-01")
        self.assertEqual(orig_b04.l10n_do_contingency_replacement_state, "accepted")
        self.assertEqual(orig_b04.l10n_do_contingency_replacement_ecf_id, repl_e34)

        # Snapshot rejects annulled original and unsupported purchase e-CF type.
        _cont2, orig_void = self._post_contingency_b01(date(2026, 10, 3))
        bad_e31 = self._draft_e_move(self.e31, invoice_date=date(2026, 10, 4))
        orig_void._l10n_do_fiscal_register_pending_contingency_replacement(bad_e31)
        orig_void.l10n_do_fiscal_ncf_number_id._l10n_do_fiscal_annul(date(2026, 10, 3), "04")
        with self.assertRaises(MappingError) as exc:
            bad_e31._timbro_snapshot()
        self.assertEqual(exc.exception.code, "contingency_origin_annulled")

        purchase_journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "purchase")], limit=1
        )
        purchase_journal.l10n_latam_use_documents = True
        e41 = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": purchase_journal.id,
                "partner_id": self.buyer.id,
                "invoice_date": date(2026, 10, 4),
                "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code("41").id,
                "invoice_line_ids": [Command.create({"name": "Compra", "quantity": 1, "price_unit": 100})],
            }
        )
        e41.sudo().with_context(l10n_do_fiscal_contingency_internal=True).write(
            {"l10n_do_contingency_origin_move_id": orig_b01.id}
        )
        with self.assertRaises(MappingError) as exc:
            e41._timbro_snapshot()
        self.assertEqual(exc.exception.code, "contingency_document_type_unsupported")

    def test_blocked_retry_reactivation_and_locked_period_submission_guard(self):
        self.timbro.businesses[self.company.vat] = business(rnc=self.company.vat, live={})
        self.company._timbro_switch_to_live()

        # Genuine HTTP 403 blocked row reactivates to retry on action_timbro_retry(), submits once, and accepts.
        _cont1, orig_1 = self._post_contingency_b01(date(2026, 7, 1))
        repl_1 = self._draft_e_move(self.e31, invoice_date=date(2026, 7, 2))
        orig_1._l10n_do_fiscal_register_pending_contingency_replacement(repl_1)
        repl_1.action_post()
        row_1 = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", repl_1.id)])
        self.timbro.contingency_refusal = problem(403, "operation_not_permitted")
        self._drain()
        self.assertEqual(row_1.state, "blocked")
        self.assertEqual(repl_1.timbro_invoice_status, "blocked")
        self.assertEqual(self.timbro.contingency_created, [])

        self.timbro.contingency_refusal = None
        repl_1.action_timbro_retry()
        self.assertEqual(row_1.state, "retry")
        self.assertEqual(repl_1.timbro_invoice_status, "queued")
        self._drain()
        self.assertEqual(len(self.timbro.contingency_created), 1)
        self.assertEqual(repl_1.timbro_invoice_status, "accepted")
        self.assertEqual(orig_1.l10n_do_contingency_replacement_state, "accepted")

        # Locked/filed July replacement blocked with 403 refuses retry and drain submission in August,
        # while a replacement Timbro already holds still reconciles and accepts.
        _cont2, orig_2 = self._post_contingency_b01(date(2026, 7, 3))
        repl_2 = self._draft_e_move(self.e31, invoice_date=date(2026, 7, 4))
        orig_2._l10n_do_fiscal_register_pending_contingency_replacement(repl_2)
        repl_2.action_post()
        row_2 = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", repl_2.id)])
        self.timbro.contingency_refusal = problem(403, "operation_not_permitted")
        self._drain()
        self.assertEqual(row_2.state, "blocked")
        self.assertEqual(repl_2.timbro_invoice_status, "blocked")

        self.timbro.contingency_refusal = None
        with freeze_time("2026-08-02 16:00:00"):
            self.company.tax_lock_date = date(2026, 7, 31)
            try:
                with self.assertRaisesRegex(UserError, "locked"):
                    repl_2.action_timbro_retry()
                self.assertEqual(repl_2.timbro_invoice_status, "blocked")
                self.assertEqual(row_2.state, "blocked")

                # Checking status + draining makes zero create calls and blocks with contingency_period_locked.
                repl_2.action_timbro_check_status()
                self.assertEqual(row_2.state, "retry")
                self._drain()
                self.assertEqual(len(self.timbro.contingency_created), 1)
                self.assertEqual(row_2.state, "blocked")
                self.assertEqual(row_2.last_error_code, "contingency_period_locked")

                # If Timbro already holds the invoice (find_invoice returns projection), reconciliation still accepts.
                self.timbro._accept(json.loads(row_2.payload_json), self.company.vat)
                repl_2.action_timbro_check_status()
                self._drain()
                self.assertEqual(len(self.timbro.contingency_created), 1)
                self.assertEqual(repl_2.timbro_invoice_status, "accepted")
                self.assertEqual(orig_2.l10n_do_contingency_replacement_state, "accepted")
            finally:
                self.company.tax_lock_date = False

        if "l10n_do_dgii_reports.declaration" in self.env:
            _cont3, orig_3 = self._post_contingency_b01(date(2026, 7, 5))
            repl_3 = self._draft_e_move(self.e31, invoice_date=date(2026, 7, 6))
            orig_3._l10n_do_fiscal_register_pending_contingency_replacement(repl_3)
            repl_3.action_post()
            row_3 = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", repl_3.id)])
            self.timbro.contingency_refusal = problem(403, "operation_not_permitted")
            self._drain()
            self.timbro.contingency_refusal = None
            decl = self.env["l10n_do_dgii_reports.declaration"].create(
                {
                    "company_id": self.company.id,
                    "period_year": 2026,
                    "period_month": "7",
                    "declaration_type": "it1",
                }
            )
            self.env.cr.execute("UPDATE l10n_do_dgii_reports_declaration SET state = 'filed' WHERE id = %s", [decl.id])
            decl.invalidate_recordset(["state"])
            with freeze_time("2026-08-02 16:00:00"):
                with self.assertRaisesRegex(UserError, "already filed"):
                    repl_3.action_timbro_retry()
                self.assertEqual(repl_3.timbro_invoice_status, "blocked")
                repl_3.action_timbro_check_status()
                self._drain()
                self.assertEqual(len(self.timbro.contingency_created), 1)
                self.assertEqual(row_3.state, "blocked")
                self.assertEqual(row_3.last_error_code, "contingency_period_locked")

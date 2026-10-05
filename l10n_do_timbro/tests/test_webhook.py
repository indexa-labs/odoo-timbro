import base64
import hashlib
import hmac
import json
import time
import uuid
from datetime import timedelta
from unittest.mock import Mock, patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import HttpCase, TransactionCase, tagged
from timbro_invoices import InvalidWebhook

from ..models.client import TimbroHttpError, TimbroInvoiceFile
from ..models.outbox import LeaseLost
from ..models.readiness_projection import DOCUMENT_TYPES
from .common import connect_timbro, custody_readiness

SECRET = "whsec_" + base64.b64encode(bytes(range(32))).decode()
OPERATION_ID = "44444444-4444-4444-8444-444444444444"


def signed_event(binding, *, event_id=None, event_type="invoice.accepted", **changes):
    event = {
        "apiVersion": "2026-09-08",
        "object": "event",
        "id": event_id or str(uuid.uuid4()),
        "organizationId": binding.organization_id,
        "environment": binding.environment,
        "occurredAt": "2026-10-01T12:00:00Z",
        "sequence": "1",
        "type": event_type,
        "data": {"id": OPERATION_ID, "sourceConnectionId": binding.source_connection_id},
        **changes,
    }
    body = json.dumps(event, separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    signature = base64.b64encode(
        hmac.digest(bytes(range(32)), event["id"].encode() + b"." + timestamp.encode() + b"." + body, "sha256")
    ).decode()
    return body, {"webhook-id": event["id"], "webhook-timestamp": timestamp, "webhook-signature": f"v1,{signature}"}


def active_binding(env):
    company = env.company
    company.vat = "131793916"
    connect_timbro(company, timbro_fiscal_readiness_state="ready")
    env["ir.config_parameter"].sudo().set_str("web.base.url", "https://erp.example.com")
    binding = env["l10n_do_timbro.webhook_binding"]._ensure_for_company(company, custody_readiness())
    binding.with_context(timbro_internal_webhook=True).write(
        {"state": "active", "endpoint_id": str(uuid.uuid4()), "secret": SECRET}
    )
    return binding


@tagged("post_install", "-at_install")
class TimbroWebhookTests(TransactionCase):
    def setUp(self):
        super().setUp()
        self.binding = active_binding(self.env)
        self.company = self.env.company
        self.env.ref("base.DOP").active = True
        self.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(
            l10n_do_timbro_readiness_internal=True
        ).create([{"company_id": self.company.id, "document_type": code, "status": "ready"} for code in DOCUMENT_TYPES])

    def _invoice(self):
        journal = self.env["account.journal"].search(
            [("type", "=", "sale"), ("company_id", "=", self.company.id)], limit=1
        )
        income = self.env["account.account"].search(
            [("account_type", "=", "income"), ("company_ids", "in", self.company.ids)], limit=1
        )
        tax = self.env["account.tax"].create(
            {
                "name": "Callback ITBIS",
                "amount": 18,
                "company_id": self.company.id,
                "l10n_do_fiscal_tax_treatment": "itbis_18",
            }
        )
        partner = self.env["res.partner"].create(
            {"name": "Callback buyer", "vat": "101850043", "country_id": self.env.ref("base.do").id}
        )
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": journal.id,
                "partner_id": partner.id,
                "currency_id": self.env.ref("base.DOP").id,
                "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code("31").id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Service",
                            "account_id": income.id,
                            "price_unit": 100,
                            "tax_ids": [Command.set(tax.ids)],
                        }
                    )
                ],
            }
        )
        move.action_post()
        return move, self.env["l10n_do_timbro.outbox"].sudo().search([("move_id", "=", move.id)], limit=1)

    def _operation(self, row, *, outcome="accepted", files="pending"):
        request = json.loads(row.payload_json)
        return {
            "id": OPERATION_ID,
            "invoiceReference": request["invoiceReference"],
            "type": request["type"],
            "environment": "sandbox",
            "source": {"id": row.source_id, "version": row.source_version, "contentSha256": "a" * 64},
            "status": outcome,
            "fiscalIdentity": {"type": request["type"], "eNcf": "E318000000099"},
            "acceptedAt": "2026-10-01T12:00:00Z" if outcome == "accepted" else None,
            "files": {"xml": {"status": files}, "pdf": {"status": files}},
            "diagnostics": [],
        }

    def _receipt(self, **changes):
        body, headers = signed_event(self.binding, **changes)
        return self.binding._receive(body, headers)

    def _process_receipt(self, receipt, client):
        claimed = self.env["l10n_do_timbro.webhook_receipt"]._claim_next()
        self.assertEqual(claimed, receipt)
        with patch.object(type(self.binding), "_client", return_value=client):
            receipt._process_claimed()
        receipt.invalidate_recordset()

    def test_signature_scope_dedup_and_unknown_invoice_event_rejection(self):
        body, headers = signed_event(self.binding)
        receipt = self.binding._receive(body, headers)
        self.assertEqual(self.binding._receive(body, headers), receipt)
        self.assertEqual(receipt.payload_json, body.decode())
        for changed_body, changed_headers in (
            (body + b" ", headers),
            (body, {**headers, "webhook-id": str(uuid.uuid4())}),
            signed_event(self.binding, organizationId=str(uuid.uuid4())),
            signed_event(self.binding, environment="production"),
            signed_event(self.binding, data={"id": OPERATION_ID, "sourceConnectionId": str(uuid.uuid4())}),
            signed_event(self.binding, event_id=receipt.event_id, sequence="2"),
        ):
            with self.assertRaises(InvalidWebhook):
                self.binding._receive(changed_body, changed_headers)
        future = self._receipt(event_type="invoice.futureEvent")
        self.assertEqual(future.state, "unsupported")
        self.assertFalse(future.operation_id)
        self.assertEqual(self.env["l10n_do_timbro.webhook_receipt"].search_count([]), 2)

    def test_early_callback_fences_late_submission_and_updates_native_invoice(self):
        move, row = self._invoice()
        original_request = row.payload_json
        row = self.env["l10n_do_timbro.outbox"]._claim_next(self.company.ids)
        old_token = row.lease_token
        receipt = self._receipt()
        client = Mock()
        client.find_invoice.return_value = None
        client.retrieve_invoice.return_value = self._operation(row)
        self._process_receipt(receipt, client)
        row.invalidate_recordset()
        self.assertEqual(row.operation_id, OPERATION_ID)
        self.assertEqual(row.payload_json, original_request)
        self.assertEqual(row.state, "retry")
        with self.assertRaises(LeaseLost):
            row._assert_lease(old_token)
        row = self.env["l10n_do_timbro.outbox"]._claim_next(self.company.ids)
        with patch.object(type(row), "_client", return_value=client):
            row._process_claimed()
        client.create_invoice.assert_not_called()
        move.invalidate_recordset()
        row.invalidate_recordset()
        self.assertEqual(move.timbro_operation_status, "accepted")
        self.assertEqual(move.timbro_operation_id, OPERATION_ID)
        self.assertEqual(move.timbro_fiscal_number, "E318000000099")
        self.assertEqual(move.timbro_artifact_archive_status, "pending")
        self.assertEqual(row.state, "retry")
        self.assertEqual(receipt.state, "processed")
        self.env.flush_all()
        history_count = len(move.message_ids)
        duplicate = self._receipt(event_id=receipt.event_id)
        self.assertEqual(duplicate, receipt)
        self.env.flush_all()
        self.assertEqual(len(move.message_ids), history_count)

    def test_foreign_source_and_wrong_operation_never_schedule_an_invoice(self):
        _move, row = self._invoice()
        for modification, code in (
            ({"source": {"id": "foreign-source", "version": "1"}}, "webhook_source_not_retained"),
            ({"environment": "production"}, "webhook_operation_scope_mismatch"),
            ({"id": str(uuid.uuid4())}, "webhook_operation_scope_mismatch"),
        ):
            receipt = self._receipt()
            client = Mock()
            client.find_invoice.return_value = None
            client.retrieve_invoice.return_value = {**self._operation(row), **modification}
            self._process_receipt(receipt, client)
            self.assertEqual(receipt.state, "blocked")
            self.assertEqual(receipt.last_error_code, code)
        row.invalidate_recordset()
        self.assertFalse(row.operation_id)
        self.assertEqual(row.state, "pending")

    def test_outage_retains_receipt_then_recovers_by_authoritative_read(self):
        _move, row = self._invoice()
        receipt = self._receipt()
        client = Mock()
        client.find_invoice.return_value = None
        client.retrieve_invoice.side_effect = TimbroHttpError(
            "transport_error", "Offline", retryable=True, action="Retry"
        )
        self._process_receipt(receipt, client)
        self.assertEqual(receipt.state, "pending")
        receipt.with_context(timbro_internal_webhook=True).write({"next_attempt_at": fields.Datetime.now()})
        client.retrieve_invoice.side_effect = None
        client.retrieve_invoice.return_value = self._operation(row)
        self._process_receipt(receipt, client)
        self.assertEqual(receipt.state, "processed")
        self.assertEqual(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", row.move_id.id)]), 1)

    def test_registration_retry_retains_exact_setup_and_refuses_unrecoverable_secret(self):
        key, url = self.binding.registration_key, self.binding.url
        self.binding.with_context(timbro_internal_webhook=True).write({"state": "pending", "secret": False})
        client = Mock()
        client.find_invoice.return_value = None
        client.register_webhook.side_effect = TimbroHttpError(
            "transport_error", "Offline", retryable=True, action="Retry"
        )
        binding = self.env["l10n_do_timbro.webhook_binding"]._claim_registration()
        with patch.object(type(binding), "_client", return_value=client):
            binding._register_claimed()
        binding.invalidate_recordset()
        self.assertEqual(binding.state, "pending")
        binding.with_context(timbro_internal_webhook=True).write({"next_attempt_at": fields.Datetime.now()})
        client.register_webhook.side_effect = None
        client.register_webhook.return_value = {
            "webhookEndpoint": {
                "id": str(uuid.uuid4()),
                "sourceConnectionId": binding.source_connection_id,
                "environment": binding.environment,
                "url": url,
                "status": "active",
            },
            "signingSecret": None,
        }
        binding = self.env["l10n_do_timbro.webhook_binding"]._claim_registration()
        with patch.object(type(binding), "_client", return_value=client):
            binding._register_claimed()
        binding.invalidate_recordset()
        self.assertEqual(binding.state, "blocked")
        self.assertEqual(binding.last_error_code, "webhook_signing_secret_unavailable")
        self.assertEqual(client.register_webhook.call_args_list[0], client.register_webhook.call_args_list[1])
        client.register_webhook.assert_called_with(url, key)

    def test_replaced_connection_and_private_records_are_refused(self):
        public = self.env.ref("base.public_user")
        for model in ("l10n_do_timbro.webhook_binding", "l10n_do_timbro.webhook_receipt"):
            with self.assertRaises(AccessError):
                self.env[model].with_user(public).search([])
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {"timbro_source_connection_id": str(uuid.uuid4())}
        )
        with self.assertRaises(InvalidWebhook):
            self._receipt()
        with self.assertRaises(UserError):
            self.env["ir.module.module"]._timbro_assert_no_base_retained_history()

    def test_healthy_waiting_does_not_accumulate_failure_backoff(self):
        _move, row = self._invoice()
        row.with_context(timbro_internal_outbox=True).write({"attempt_count": 20})
        row = self.env["l10n_do_timbro.outbox"]._claim_next(self.company.ids)
        client = Mock()
        client.find_invoice.return_value = None
        client.create_invoice.return_value = self._operation(row, outcome="processing")
        now = fields.Datetime.now()
        with patch.object(type(row), "_client", return_value=client):
            row._process_claimed()
        row.invalidate_recordset()
        self.assertLessEqual(row.next_attempt_at, now + timedelta(minutes=6))
        self.assertFalse(row.last_error_code)
        self.assertEqual(row.failure_count, 0)
        row.with_context(timbro_internal_outbox=True).write({"next_attempt_at": fields.Datetime.now()})
        row = self.env["l10n_do_timbro.outbox"]._claim_next(self.company.ids)
        client.retrieve_invoice.side_effect = TimbroHttpError(
            "transport_error", "Offline", retryable=True, action="Retry"
        )
        with patch.object(type(row), "_client", return_value=client):
            row._process_claimed()
        row.invalidate_recordset()
        self.assertEqual(row.failure_count, 1)
        self.assertLessEqual(row.next_attempt_at, now + timedelta(minutes=3))

    def test_delayed_files_complete_from_ready_callback_before_reconciliation(self):
        move, row = self._invoice()
        client = Mock()
        client.find_invoice.return_value = None
        pending = self._operation(row)
        client.create_invoice.return_value = pending
        row = self.env["l10n_do_timbro.outbox"]._claim_next(self.company.ids)
        with patch.object(type(row), "_client", return_value=client):
            row._process_claimed()
        row.invalidate_recordset()
        move.invalidate_recordset()
        sender = self.env["account.move.send"]
        self.assertTrue(sender._timbro_fiscal_delivery_blocker(move))
        self.assertGreater(row.next_attempt_at, fields.Datetime.now())
        xml = TimbroInvoiceFile(OPERATION_ID, b"<ECF/>", "application/xml", hashlib.sha256(b"<ECF/>").hexdigest(), 6)
        pdf = TimbroInvoiceFile(
            OPERATION_ID, b"%PDF-example", "application/pdf", hashlib.sha256(b"%PDF-example").hexdigest(), 12
        )
        ready = self._operation(row, files="ready")
        ready["files"]["xml"].update({"sha256": xml.sha256})
        ready["files"]["pdf"].update({"pdfSha256": pdf.sha256})
        client.retrieve_invoice.return_value = ready
        client.download_invoice_file.side_effect = lambda _operation, kind: xml if kind == "xml" else pdf
        receipt = self._receipt(event_type="invoice.ready")
        self._process_receipt(receipt, client)
        row = self.env["l10n_do_timbro.outbox"]._claim_next(self.company.ids)
        self.assertTrue(row)
        with patch.object(type(row), "_client", return_value=client):
            row._process_claimed()
        move.invalidate_recordset()
        self.assertFalse(sender._timbro_fiscal_delivery_blocker(move))
        self.assertEqual(move.timbro_artifact_archive_status, "ready")
        self.assertEqual(len(sender._get_invoice_extra_attachments(move)), 2)
        self.assertEqual(bytes(move._get_invoice_legal_documents("pdf")[0]["content"]), pdf.content)
        self.assertEqual(client.create_invoice.call_count, 1)
        self.assertEqual(
            self.binding._receive(*signed_event(self.binding, event_id=receipt.event_id, event_type="invoice.ready")),
            receipt,
        )

    def test_artifact_network_precedes_fenced_application(self):
        move, row = self._invoice()
        operation = self._operation(row, files="ready")
        xml = TimbroInvoiceFile(OPERATION_ID, b"<ECF/>", "application/xml", hashlib.sha256(b"<ECF/>").hexdigest(), 6)
        pdf = TimbroInvoiceFile(
            OPERATION_ID, b"%PDF-example", "application/pdf", hashlib.sha256(b"%PDF-example").hexdigest(), 12
        )
        operation["files"]["xml"].update({"sha256": xml.sha256})
        operation["files"]["pdf"].update({"pdfSha256": pdf.sha256})
        client = Mock()
        client.find_invoice.return_value = None
        client.create_invoice.return_value = operation
        stages = []

        def download(_operation_id, kind):
            stages.append(kind)
            self.assertNotIn("apply", stages)
            return xml if kind == "xml" else pdf

        client.download_invoice_file.side_effect = download
        row = self.env["l10n_do_timbro.outbox"]._claim_next(self.company.ids)
        original_assert = type(row)._assert_lease

        def assert_fence(record, token):
            stages.append("apply")
            return original_assert(record, token)

        with (
            patch.object(type(row), "_client", return_value=client),
            patch.object(type(row), "_assert_lease", assert_fence),
        ):
            row._process_claimed()
        move.invalidate_recordset()
        self.assertEqual(stages, ["xml", "pdf", "apply"])
        self.assertEqual(move.timbro_artifact_archive_status, "ready")
        self.assertEqual(
            self.env["ir.attachment"].search_count(
                [("res_model", "=", "account.move"), ("res_id", "=", move.id), ("timbro_invoice_id", "=", OPERATION_ID)]
            ),
            2,
        )


@tagged("post_install", "-at_install")
class TimbroWebhookHttpTests(HttpCase):
    def test_signed_http_receipt_wakes_native_work_and_refuses_tampering(self):
        binding = active_binding(self.env)
        body, headers = signed_event(binding)
        path = f"/timbro/webhook/{binding.token}"
        response = self.url_open(path, data=body, headers={**headers, "Content-Type": "application/json"})
        self.assertEqual(response.status_code, 204)
        receipt = self.env["l10n_do_timbro.webhook_receipt"].search([("event_id", "=", headers["webhook-id"])])
        self.assertEqual(len(receipt), 1)
        self.assertEqual(receipt.state, "pending")
        self.assertTrue(
            self.env["ir.cron.trigger"].search_count(
                [("cron_id", "=", self.env.ref("l10n_do_timbro.ir_cron_timbro_webhook").id)]
            )
        )
        self.assertEqual(self.url_open(path, data=body, headers=headers).status_code, 204)
        self.assertEqual(self.url_open(path, data=body + b" ", headers=headers).status_code, 400)
        self.assertEqual(
            self.env["l10n_do_timbro.webhook_receipt"].search_count([("event_id", "=", headers["webhook-id"])]), 1
        )

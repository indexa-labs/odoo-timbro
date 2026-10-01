# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import base64
from unittest.mock import patch

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError
from odoo.tests import new_test_user, tagged


@tagged("post_install", "-at_install")
class TimbroAccountMoveSendTests(AccountTestInvoicingCommon):
    _test_user_groups = None

    @classmethod
    @AccountTestInvoicingCommon.setup_country("do")
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.env.user.company_ids |= cls.company
        cls.customer = cls.partner_a
        cls.document_type = cls.env["l10n_latam.document.type"]._timbro_for_code("32")
        cls.invoice_user = new_test_user(
            cls.env,
            login="timbro-invoice-sender",
            groups="account.group_account_invoice",
            name="Invoice sender",
            company_id=cls.company.id,
        )

    def _posted_invoice(self):
        invoice = self._create_invoice(
            invoice_date="2026-09-30",
            l10n_latam_document_type_id=self.document_type,
        )
        with (
            patch.object(type(invoice), "_timbro_assert_posting_readiness"),
            patch.object(type(invoice), "_timbro_enqueue_issue"),
        ):
            invoice.action_post()
        return invoice

    def _mark_fiscal_state(self, invoice, *, status, pdf_status="ready", xml_status="ready"):
        invoice.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_source_id": "operation-32-1",
                "timbro_operation_id": "operation-32-1",
                "timbro_operation_status": status,
                "timbro_printed_representation_status": pdf_status,
                "timbro_printed_representation_artifact_id": "artifact-pdf-1",
                "timbro_printed_representation_sha256": "a" * 64,
                "timbro_signed_document_status": xml_status,
                "timbro_signed_document_artifact_id": "artifact-xml-1",
                "timbro_signed_document_sha256": "b" * 64,
            }
        )

    def _create_fiscal_artifacts(self, invoice):
        artifacts = self.env["ir.attachment"].sudo().with_context(l10n_do_timbro_internal_artifact=True)
        return artifacts.create(
            [
                {
                    "name": "fiscal-copy.pdf",
                    "type": "binary",
                    "raw": b"%PDF-1.7 fiscal",
                    "mimetype": "application/pdf",
                    "res_model": invoice._name,
                    "res_id": invoice.id,
                    "company_id": invoice.company_id.id,
                    "timbro_artifact_id": "artifact-pdf-1",
                    "timbro_artifact_kind": "printed_representation",
                    "timbro_artifact_sha256": "a" * 64,
                    "timbro_operation_id": "operation-32-1",
                },
                {
                    "name": "signed-document.xml",
                    "type": "binary",
                    "raw": b"<signed/>",
                    "mimetype": "application/xml",
                    "res_model": invoice._name,
                    "res_id": invoice.id,
                    "company_id": invoice.company_id.id,
                    "timbro_artifact_id": "artifact-xml-1",
                    "timbro_artifact_kind": "signed_complete_document",
                    "timbro_artifact_sha256": "b" * 64,
                    "timbro_operation_id": "operation-32-1",
                },
            ]
        )

    def test_accepted_ecf_uses_archived_pdf_and_xml_for_native_delivery(self):
        invoice = self._posted_invoice()
        self._mark_fiscal_state(invoice, status="accepted")
        artifacts = self._create_fiscal_artifacts(invoice)
        invoice.sudo().invoice_pdf_report_file = base64.b64encode(b"%PDF-1.7 old accounting copy").decode()
        self.assertTrue(invoice.invoice_pdf_report_id)

        sender = self.env["account.move.send"].with_user(self.invoice_user)
        attachments = sender._get_invoice_extra_attachments(invoice.with_user(self.invoice_user))
        self.assertEqual(set(attachments.ids), set(artifacts.ids))

        invoices_data = {invoice.sudo(): {"pdf_report": self.env.ref("account.account_invoices")}}
        sender._prepare_invoice_pdf_report(invoices_data)
        self.assertEqual(invoices_data[invoice]["pdf_attachment_values"]["raw"], artifacts[0].raw)
        self.assertEqual(invoices_data[invoice]["pdf_attachment_values"]["res_field"], "invoice_pdf_report_file")

    def test_native_generation_and_download_use_fiscal_pdf_when_generic_cache_exists(self):
        invoice = self._posted_invoice()
        self._mark_fiscal_state(invoice, status="accepted")
        artifacts = self._create_fiscal_artifacts(invoice)
        invoice.sudo().invoice_pdf_report_file = base64.b64encode(b"%PDF-1.7 old accounting copy").decode()
        old_cache_id = invoice.invoice_pdf_report_id.id

        sender = self.env["account.move.send"].with_user(self.invoice_user)
        user_invoice = invoice.with_user(self.invoice_user)
        sending_data = sender._get_default_sending_settings(
            user_invoice,
            sending_methods=[],
            invoice_edi_format=False,
        )
        sender._generate_invoice_documents({user_invoice: sending_data})

        self.assertEqual(user_invoice.invoice_pdf_report_id.id, old_cache_id)
        pdf_documents = user_invoice._get_invoice_legal_documents("pdf")
        all_documents = user_invoice._get_invoice_legal_documents_all()
        self.assertEqual(pdf_documents[0]["content"], artifacts[0].raw)
        self.assertEqual(
            [(document["filename"], document["content"]) for document in all_documents],
            [(attachment.name, attachment.raw) for attachment in artifacts],
        )

    def test_pending_and_incomplete_ecf_are_blocked_at_ui_and_direct_send_seams(self):
        invoice = self._posted_invoice()
        self._mark_fiscal_state(invoice, status="outcome_unknown")
        sender = self.env["account.move.send"]
        move_data = {invoice: sender._get_default_sending_settings(invoice)}

        alerts = sender._get_alerts(invoice, move_data)
        self.assertEqual(alerts[f"timbro_fiscal_delivery_{invoice.id}"]["level"], "danger")
        with self.assertRaisesRegex(UserError, "has not confirmed this e-CF"):
            sender._check_sending_data(invoice)

        self._mark_fiscal_state(invoice, status="accepted", pdf_status="pending")
        with self.assertRaisesRegex(UserError, "fiscal PDF is not archived"):
            sender._check_sending_data(invoice)
        with self.assertRaisesRegex(UserError, "fiscal PDF is not archived"):
            invoice._get_invoice_legal_documents("pdf")
        with self.assertRaisesRegex(UserError, "fiscal PDF is not archived"):
            invoice._get_invoice_legal_documents_all()

    def test_invoice_without_timbro_origin_keeps_native_send_and_account_user_can_read_artifacts(self):
        invoice = self._posted_invoice()
        invoice.sudo().invoice_pdf_report_file = base64.b64encode(b"%PDF-1.7 native accounting copy").decode()
        sender = self.env["account.move.send"].with_user(self.invoice_user)
        sender._check_sending_data(invoice.with_user(self.invoice_user))
        self.assertEqual(
            sender._get_invoice_extra_attachments(invoice.with_user(self.invoice_user)),
            invoice.invoice_pdf_report_id,
        )

        self._mark_fiscal_state(invoice, status="accepted")
        artifacts = self._create_fiscal_artifacts(invoice)
        visible_attachments = sender._get_invoice_extra_attachments(invoice.with_user(self.invoice_user))
        self.assertEqual(set(visible_attachments.ids), set(artifacts.ids))

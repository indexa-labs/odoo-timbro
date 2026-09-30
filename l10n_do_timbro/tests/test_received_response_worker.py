# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class ReceivedResponseWorkerTests(TransactionCase):
    def test_response_outbox_cannot_be_deleted_by_an_ordinary_orm_unlink(self):
        company = self.env.company
        document = (
            self.env["l10n_do_timbro.received_document"]
            .sudo()
            .with_context(l10n_do_timbro_received_internal=True)
            .create(
                {
                    "company_id": company.id,
                    "source_connection_id": "50000000-0000-4000-8000-000000000005",
                    "fiscal_reception_id": "10000000-0000-4000-8000-000000000081",
                    "environment": "sandbox",
                    "fiscal_number": "E310000000081",
                    "document_type": "31",
                    "reception_state": "received",
                    "received_at": fields.Datetime.now(),
                    "issuer_tax_id": "101010101",
                    "buyer_tax_id": "131793916",
                    "response_status": "pending",
                    "hydration_state": "ready",
                }
            )
        )
        outbox = self.env["l10n_do_timbro.received_response_outbox"]._create_for_document(document, "accepted", False)

        with self.assertRaisesRegex(AccessError, "Las respuestas comerciales se conservan para auditoría"):
            outbox.unlink()

        self.assertEqual(
            self.env["l10n_do_timbro.received_response_outbox"].sudo().search_count([("id", "=", outbox.id)]),
            1,
        )

# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import hashlib
import json

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError
from odoo.modules.migration import exec_script
from odoo.tests import tagged
from odoo.tools.misc import file_path
from psycopg2 import sql


@tagged("post_install", "-at_install")
class InvoiceCutoverTests(AccountTestInvoicingCommon):
    _test_user_groups = None

    def _upgrade(self, version="20.0.1.0.0"):
        self.env.flush_all()
        exec_script(
            self.cr,
            version,
            file_path("l10n_do_timbro/migrations/20.0.1.1.0/pre-invoice-cutover.py"),
            "l10n_do_timbro",
            "pre",
            "20.0.1.1.0",
        )

    def _retained_request(self):
        move = self._create_invoice(invoice_date="2026-10-03")
        source_id = f"cutover-{move.id}"
        request = {
            "invoiceReference": source_id,
            "source": {"id": source_id, "version": "v1"},
            "type": "E32",
            "currency": "DOP",
            "paymentTerms": {"type": "immediate"},
            "items": [
                {
                    "description": "Servicio",
                    "quantity": "1",
                    "unit": "unit",
                    "kind": "service",
                    "unitPrice": "100.00",
                    "tax": {"kind": "exempt"},
                }
            ],
        }
        return (
            self.env["l10n_do_timbro.outbox"]
            .sudo()
            .with_context(timbro_internal_outbox=True)
            .create(
                {
                    "company_id": move.company_id.id,
                    "move_id": move.id,
                    "source_id": source_id,
                    "source_version": "v1",
                    "source_connection_id": "11111111-1111-4111-8111-111111111111",
                    "environment": "sandbox",
                    "service_origin": "https://api.timbro.do",
                    "payload_json": json.dumps(request),
                    "operation_id": f"operation-{move.id}",
                }
            )
        )

    def _file(self, outbox):
        content = b"<signed/>"
        return (
            self.env["ir.attachment"]
            .sudo()
            .with_context(l10n_do_timbro_internal_artifact=True)
            .create(
                {
                    "name": "fiscal.xml",
                    "raw": content,
                    "res_model": "account.move",
                    "res_id": outbox.move_id.id,
                    "company_id": outbox.company_id.id,
                    "timbro_invoice_id": outbox.operation_id,
                    "timbro_operation_id": outbox.operation_id,
                    "timbro_artifact_kind": "signed_complete_document",
                    "timbro_artifact_sha256": hashlib.sha256(content).hexdigest(),
                }
            )
        )

    def test_empty_old_schema_and_fresh_install_are_allowed(self):
        self._upgrade()
        self.cr.execute("ALTER TABLE ir_attachment RENAME COLUMN timbro_invoice_id TO cutover_saved_invoice_id")
        self._upgrade()
        self._upgrade(version=None)

    def test_canonical_retained_requests_and_files_are_unchanged(self):
        outbox = self._retained_request()
        attachment = self._file(outbox)
        before = (outbox.payload_json, attachment.raw.content, attachment.timbro_artifact_sha256)
        self._upgrade()
        self._upgrade()
        self.env.invalidate_all()
        self.assertEqual(before, (outbox.payload_json, attachment.raw.content, attachment.timbro_artifact_sha256))

    def test_legacy_and_invalid_requests_refuse_without_payload_disclosure(self):
        outbox = self._retained_request()
        for payload in ('{"id":"private-source","version":"v1"}', "private malformed JSON", "[]"):
            with self.subTest(payload=payload):
                self.cr.execute(
                    "UPDATE l10n_do_timbro_outbox SET payload_json = %s WHERE id = %s", (payload, outbox.id)
                )
                with self.assertRaises(UserError) as error:
                    self._upgrade()
                self.assertIn("1 retained requests", str(error.exception))
                self.assertNotIn("private", str(error.exception))
                self.cr.execute("SELECT payload_json FROM l10n_do_timbro_outbox WHERE id = %s", (outbox.id,))
                self.assertEqual(self.cr.fetchone()[0], payload)
                self._upgrade(version=None)

    def test_canonical_request_with_changed_source_or_invalid_items_refuses(self):
        outbox = self._retained_request()
        request = json.loads(outbox.payload_json)
        for field, value in (("source", {"id": "another-owner", "version": "v1"}), ("items", [])):
            with self.cr.savepoint():
                changed = {**request, field: value}
                self.cr.execute(
                    "UPDATE l10n_do_timbro_outbox SET payload_json = %s WHERE id = %s",
                    (json.dumps(changed), outbox.id),
                )
                with self.assertRaises(UserError):
                    self._upgrade()

    def test_missing_column_and_missing_or_wrong_file_identity_refuse(self):
        outbox = self._retained_request()
        attachment = self._file(outbox)
        before = (attachment.raw.content, attachment.timbro_artifact_sha256)
        self.env.flush_all()
        self.cr.execute("ALTER TABLE ir_attachment RENAME COLUMN timbro_invoice_id TO cutover_saved_invoice_id")
        with self.assertRaisesRegex(UserError, "1 outbound files"):
            self._upgrade()
        self.cr.execute("ALTER TABLE ir_attachment RENAME COLUMN cutover_saved_invoice_id TO timbro_invoice_id")
        for identity in (None, "different-invoice"):
            self.cr.execute("UPDATE ir_attachment SET timbro_invoice_id = %s WHERE id = %s", (identity, attachment.id))
            with self.assertRaisesRegex(UserError, "1 outbound files"):
                self._upgrade()
        self.env.invalidate_all()
        self.assertEqual(before, (attachment.raw.content, attachment.timbro_artifact_sha256))

    def test_wrong_native_file_owner_and_duplicate_identity_refuse(self):
        outbox = self._retained_request()
        attachment = self._file(outbox)
        self.env.flush_all()
        self.cr.execute("UPDATE ir_attachment SET res_id = 0 WHERE id = %s", (attachment.id,))
        with self.assertRaisesRegex(UserError, "1 outbound files"):
            self._upgrade()
        self.cr.execute("UPDATE ir_attachment SET res_id = %s WHERE id = %s", (outbox.move_id.id, attachment.id))
        self.cr.execute(
            "SELECT conname FROM pg_constraint WHERE conrelid = 'ir_attachment'::regclass "
            "AND contype = 'u' AND pg_get_constraintdef(oid) LIKE '%timbro_invoice_id%'"
        )
        constraint = self.cr.fetchone()[0]
        self.cr.execute(sql.SQL("ALTER TABLE ir_attachment DROP CONSTRAINT {}").format(sql.Identifier(constraint)))
        self._file(outbox)
        with self.assertRaisesRegex(UserError, "2 outbound files"):
            self._upgrade()

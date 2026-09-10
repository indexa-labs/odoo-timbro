"""Community Odoo 19 install/integration coverage."""

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged
from psycopg2 import IntegrityError
from unittest.mock import patch

from ..models.outbox import LeaseLost


@tagged("post_install", "-at_install")
class OdooIntegrationTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.timbro_origin = "https://timbro.example"
        cls.dop = cls.env.ref("base.DOP")
        cls.dop.active = True
        cls.journal = cls.env["account.journal"].search([
            ("type", "=", "sale"), ("company_id", "=", cls.company.id)
        ], limit=1)
        cls.income = cls.env["account.account"].search([
            ("account_type", "=", "income"), ("company_ids", "in", cls.company.ids)
        ], limit=1)
        cls.tax = cls.env["account.tax"].create({
            "name": "Timbro ITBIS 18",
            "amount": 18,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "price_include": False,
            "company_id": cls.company.id,
            "timbro_tax_treatment": "itbis_18",
        })
        cls.account_user = cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Timbro invoice user",
            "login": "timbro-invoice-user",
            "company_id": cls.company.id,
            "company_ids": [Command.set(cls.company.ids)],
            "group_ids": [Command.set([
                cls.env.ref("account.group_account_user").id,
                cls.env.ref("l10n_do_timbro.group_timbro_manager").id,
            ])],
        })

    def _invoice(self):
        return self.env["account.move"].create({
            "move_type": "out_invoice",
            "company_id": self.company.id,
            "currency_id": self.dop.id,
            "journal_id": self.journal.id,
            "partner_id": self.env["res.partner"].create({"name": "Consumer E32"}).id,
            "invoice_line_ids": [(0, 0, {
                "name": "Coffee", "account_id": self.income.id, "quantity": 1,
                "price_unit": 100, "discount": 10, "tax_ids": [(6, 0, self.tax.ids)],
            })],
            "l10n_latam_document_type_id": self.env.ref("l10n_do_timbro.l10n_do_document_type_e32").id,
        })

    def test_install_privilege_document_type_and_company_rule(self):
        group = self.env.ref("l10n_do_timbro.group_timbro_manager")
        self.assertEqual(group.privilege_id, self.env.ref("account.res_groups_privilege_accounting"))
        self.assertEqual(self.env.ref("l10n_do_timbro.l10n_do_document_type_e32").code, "32")
        self.assertIn("company_ids", self.env.ref("l10n_do_timbro.rule_timbro_outbox_company").domain_force)

    def test_post_maps_discounted_tax_inclusive_line_and_is_idempotent(self):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])
        self.assertEqual(len(row), 1)
        self.assertEqual(
            row.idempotency_key,
            f"odoo-company-{self.company.id}-account-move-{move.id}-r1",
        )
        payload = __import__("json").loads(row.payload_json)
        self.assertEqual(payload["document"]["sale"]["lines"][0]["unit_price"], "106.2000")
        self.assertTrue(payload["document"]["sale"]["internal_invoice_number"].startswith("INV/"))
        move._timbro_enqueue_issue()
        self.assertEqual(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", move.id)]), 1)

    def test_outbox_ordinary_mutation_is_forbidden_and_lease_is_fenced(self):
        move = self._invoice()
        move.action_post()
        outbox = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        with self.assertRaises(AccessError):
            outbox.with_context(timbro_internal_outbox=False).write({"payload_json": "{}"})
        with self.assertRaises(AccessError):
            outbox.with_user(self.account_user).with_context(timbro_internal_outbox=True).write({
                "payload_json": "{}",
            })
        with self.assertRaises(AccessError):
            move.with_user(self.account_user).with_context(l10n_do_timbro_internal_projection=True).write({
                "timbro_fiscal_number": "E320000000001",
            })
        outbox.sudo().with_context(timbro_internal_outbox=True).write({"state": "processing", "lease_token": "new-token"})
        with self.assertRaises(LeaseLost):
            outbox._fenced_write("stale-token", {"state": "succeeded"})

    def test_company_rule_hides_other_company_payload(self):
        company_two = self.env["res.company"].sudo().create({"name": "Timbro Other Company"})
        journal_two = self.env["account.journal"].sudo().create({
            "name": "Other Sale", "code": "T2S", "type": "sale", "company_id": company_two.id,
        })
        move_two = self.env["account.move"].sudo().create({
            "move_type": "entry", "company_id": company_two.id, "journal_id": journal_two.id,
        })
        request = {
            "source_record_id": f"odoo.account.move:{company_two.id}:{move_two.id}",
            "source_revision": 1, "document": {"private": "company-two"},
        }
        self.env["l10n_do_timbro.outbox"].sudo()._create_from_move(move_two, request)
        visible = self.env["l10n_do_timbro.outbox"].with_user(self.account_user).with_context(
            allowed_company_ids=[self.company.id]
        ).search([])
        self.assertNotIn(move_two.id, visible.mapped("move_id").ids)

    def test_external_number_is_valid_unique_and_immutable_after_post(self):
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
        first.action_post()
        with self.assertRaises(UserError):
            first.write({"timbro_external_fiscal_number": second_number})

    def _projection(self, operation_id, outcome, signed_status, printed_status):
        fixture_numbers = {
            "op-pending": 8000000001,
            "op-ready": 8000000002,
            "op-unavailable": 8000000003,
            "op-stale": 8000000004,
        }
        fiscal_number = f"E32{fixture_numbers.get(operation_id, 8000000099):010d}"
        return {
            "id": operation_id,
            "outcome": {"outcome": outcome, "fiscal_identity": {"fiscal_number": fiscal_number}},
            "signed_document": {"status": signed_status, "sha256": "a" * 64},
            "printed_representation": {
                "status": printed_status,
                "result_code": "renderer_failed" if printed_status == "unavailable" else None,
                "pdf_sha256": "b" * 64,
                "byte_length": 120,
                "page_count": 1,
                "profile_identity": {"profile": "a4", "profile_version": "a4.v1"},
            },
            "diagnostics": [],
        }

    def _process_projection(self, projection):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        row.sudo().with_context(timbro_internal_outbox=True).write({"state": "processing", "lease_token": projection["id"]})

        class FakeClient:
            def issue(self, payload, key):
                return projection

            def get(self, operation_id):
                return projection

        with patch.object(type(row), "_client", return_value=FakeClient()):
            row._process_claimed()
        row.invalidate_recordset()
        move.invalidate_recordset()
        return move, row

    def test_projection_operation_and_artifact_lifecycle(self):
        pending_move, pending_row = self._process_projection(self._projection("op-pending", "accepted", "pending", "pending"))
        self.assertEqual(pending_row.state, "retry")
        self.assertEqual(pending_move.timbro_operation_id, "op-pending")

        ready_move, ready_row = self._process_projection(self._projection("op-ready", "accepted", "ready", "ready"))
        self.assertEqual(ready_row.state, "succeeded")
        self.assertEqual(ready_move.timbro_printed_representation_profile_version, "a4.v1")

        unavailable_move, unavailable_row = self._process_projection(self._projection("op-unavailable", "accepted", "ready", "unavailable"))
        self.assertEqual(unavailable_row.state, "blocked")
        self.assertEqual(unavailable_row.last_error_code, "artifact_unavailable")
        self.assertEqual(unavailable_move.timbro_printed_representation_result_code, "renderer_failed")

    def test_stale_projection_cannot_overwrite_newer_lease(self):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        row.sudo().with_context(timbro_internal_outbox=True).write({"state": "processing", "lease_token": "old-token"})
        self.env.flush_all()
        old_token = row.lease_token
        self.env.cr.execute(
            f"UPDATE {row._table} SET lease_token = %s WHERE id = %s", ("new-token", row.id)
        )

        class FakeClient:
            def issue(self, payload, key):
                return self.projection

            def get(self, operation_id):
                return self.projection

            projection = self._projection("op-stale", "accepted", "ready", "ready")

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

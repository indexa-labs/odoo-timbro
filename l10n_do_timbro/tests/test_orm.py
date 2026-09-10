"""Community Odoo 19 install/integration coverage."""

import unittest

try:
    from odoo.exceptions import AccessError
    from odoo.tests.common import TransactionCase, tagged
    from l10n_do_timbro.models.outbox import LeaseLost
except ModuleNotFoundError:  # pragma: no cover - exercised only outside Odoo
    class OdooIntegrationTests(unittest.TestCase):
        @unittest.skip("Odoo 19 is not installed in this Python environment")
        def test_community_install_suite_requires_odoo(self):
            pass
else:
    @tagged("post_install", "-at_install")
    class OdooIntegrationTests(TransactionCase):
        @classmethod
        def setUpClass(cls):
            super().setUpClass()
            cls.company = cls.env.company
            cls.company.timbro_origin = "https://timbro.example"
            cls.journal = cls.env["account.journal"].search([
                ("type", "=", "sale"), ("company_id", "=", cls.company.id)
            ], limit=1)
            cls.income = cls.env["account.account"].search([
                ("account_type", "=", "income"), ("company_id", "=", cls.company.id)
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

        def _invoice(self):
            return self.env["account.move"].create({
                "move_type": "out_invoice",
                "company_id": self.company.id,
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
            self.assertEqual(row.idempotency_key, f"odoo-account-move-{move.id}-r1")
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
            outbox.sudo().with_context(timbro_internal_outbox=True).write({"state": "processing", "lease_token": "new-token"})
            with self.assertRaises(LeaseLost):
                outbox._fenced_write("stale-token", {"state": "succeeded"})

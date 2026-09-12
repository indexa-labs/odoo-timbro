"""Community Odoo 19 install/integration coverage."""

import os

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged
from psycopg2 import IntegrityError
from unittest.mock import patch

from ..models.client import TimbroArtifact, TimbroHttpError
from ..models.outbox import LeaseLost


SOURCE_TEST_CREDENTIAL = (
    "tmb_sandbox_MDEyMzQ1Njc4OWFiY2RlZg."
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY"
)


@tagged("post_install", "-at_install")
class OdooIntegrationTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "timbro_origin": "https://timbro.example",
            "timbro_credential_parameter": "TIMBRO_TEST_SOURCE_CREDENTIAL",
            "timbro_connection_state": "connected",
            "timbro_fiscal_readiness_state": "ready",
        })
        cls._previous_test_credential = os.environ.get("TIMBRO_TEST_SOURCE_CREDENTIAL")
        os.environ["TIMBRO_TEST_SOURCE_CREDENTIAL"] = SOURCE_TEST_CREDENTIAL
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

    @classmethod
    def tearDownClass(cls):
        if cls._previous_test_credential is None:
            os.environ.pop("TIMBRO_TEST_SOURCE_CREDENTIAL", None)
        else:
            os.environ["TIMBRO_TEST_SOURCE_CREDENTIAL"] = cls._previous_test_credential
        super().tearDownClass()

    def _invoice(self, document_type="32", move_type="out_invoice", partner=None, **extra):
        values = {
            "move_type": move_type,
            "company_id": self.company.id,
            "currency_id": self.dop.id,
            "journal_id": self.journal.id,
            "partner_id": (partner or self.env["res.partner"].create({"name": "Consumer E32"})).id,
            "invoice_line_ids": [(0, 0, {
                "name": "Coffee", "account_id": self.income.id, "quantity": 1,
                "price_unit": 100, "discount": 10, "tax_ids": [(6, 0, self.tax.ids)],
            })],
            "l10n_latam_document_type_id": self.env.ref(f"l10n_do_timbro.l10n_do_document_type_e{document_type}").id,
        }
        values.update(extra)
        return self.env["account.move"].create(values)

    def test_install_privilege_document_type_and_company_rule(self):
        group = self.env.ref("l10n_do_timbro.group_timbro_manager")
        self.assertEqual(group.privilege_id, self.env.ref("account.res_groups_privilege_accounting"))
        self.assertEqual(self.env.ref("l10n_do_timbro.l10n_do_document_type_e32").code, "32")
        self.assertIn("company_ids", self.env.ref("l10n_do_timbro.rule_timbro_outbox_company").domain_force)

    def test_explicit_foreign_identity_does_not_require_a_guessed_country(self):
        partner = self.env["res.partner"].create({
            "name": "Visitor Example",
            "vat": "PASSPORT-42",
            "timbro_fiscal_identity_kind": "foreign",
        })
        move = self._invoice(partner=partner)
        self.assertEqual(move._timbro_buyer_snapshot(partner), {
            "identity_kind": "foreign",
            "foreign_identifier": "PASSPORT-42",
            "legal_name": "Visitor Example",
        })

    def test_outbound_connection_binds_company_and_confirms_in_durable_steps(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "vat": "1-01-23456-7",
            "timbro_environment": "sandbox",
            "timbro_credential_parameter": "TIMBRO_TEST_SOURCE_CREDENTIAL",
            "timbro_origin": "https://api.timbro.dev",
            "timbro_connection_state": "not_configured",
            "timbro_fiscal_readiness_state": "not_ready",
            "timbro_source_connection_id": False,
        })
        Attempt = self.env["l10n_do_timbro.connection_attempt"]
        credential = SOURCE_TEST_CREDENTIAL
        with patch.dict(os.environ, {"TIMBRO_TEST_SOURCE_CREDENTIAL": credential}):
            attempt = Attempt._start_for_company(self.company, process=False)
        request_id = "10000000-0000-4000-8000-000000000001"
        source_id = "20000000-0000-4000-8000-000000000002"

        class FakeDirectClient:
            def __init__(self):
                self.requests = []

            def create(self, payload):
                self.requests.append(payload)
                return {
                    "request_id": request_id,
                    "user_code": "ABC234EFGH",
                    "verification_uri": "https://app.timbro.dev/onboarding/direct-connection?user_code=ABC234EFGH",
                    "expires_at": "2030-01-01T00:00:00Z",
                    "polling_secret": payload["polling_secret"],
                }

            def poll(self, received_request_id, polling_secret):
                self.assert_secret(polling_secret)
                return {
                    "request_id": received_request_id,
                    "state": "approved",
                    "source_connection_id": source_id,
                    "expires_at": "2030-01-01T00:00:00Z",
                }

            def confirm(self, received_source_id, credential):
                assert credential == SOURCE_TEST_CREDENTIAL
                return {"source_connection_id": received_source_id, "confirmed": True}

            @staticmethod
            def assert_secret(value):
                assert value and len(value) >= 43

        client = FakeDirectClient()

        def process(stage):
            attempt.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
                "state": stage,
                "lease_token": f"lease-{stage}",
                "lease_until": fields.Datetime.now(),
            })
            with patch.object(type(attempt), "_direct_client", autospec=True, return_value=client):
                attempt._process_claimed()
            attempt.invalidate_recordset()

        process("queued_create")
        self.assertEqual(attempt.state, "pending_approval")
        self.assertEqual(attempt.company_tax_id, "101234567")
        self.assertEqual(client.requests[0]["company_tax_id"], "101234567")
        self.assertEqual(client.requests[0]["client_request_id"], attempt.client_request_id)
        self.assertEqual(
            set(client.requests[0]["credential_proof"]),
            {"key_id", "secret_sha256"},
        )
        self.assertNotIn("code_challenge", client.requests[0])
        self.assertTrue(attempt.verification_uri.startswith("https://app.timbro.dev/"))

        with patch.dict(os.environ, {"TIMBRO_TEST_SOURCE_CREDENTIAL": credential}):
            process("pending_approval")
            self.assertEqual(attempt.state, "connected")
            self.assertEqual(self.company.timbro_connection_state, "connected")
            self.assertEqual(self.company.timbro_source_connection_id, source_id)
            self.assertEqual(self.company._timbro_source_credential(), credential)
        self.assertEqual(self.company.timbro_connection_state, "connected")
        self.assertEqual(self.company.timbro_source_connection_id, source_id)
        self.assertFalse(self.env["ir.config_parameter"].sudo().get_param(
            f"l10n_do_timbro.company.{self.company.id}.source_credential"
        ))
        self.assertFalse(attempt.active_company_key)
        self.assertFalse(attempt.credential_key_id)
        self.assertFalse(attempt.credential_secret_sha256)
        for kind in ("polling_secret",):
            self.assertFalse(attempt._secret(kind))

    def test_posting_requires_current_fiscal_readiness_for_connected_company(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "timbro_connection_state": "not_configured",
            "timbro_fiscal_readiness_state": "not_ready",
        })
        disconnected = self._invoice()
        with self.assertRaisesRegex(UserError, "Connect this Odoo company"):
            disconnected.action_post()
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "timbro_connection_state": "connected",
            "timbro_fiscal_readiness_state": "not_ready",
            "timbro_numbering_mode": "external",
            "timbro_credential_parameter": "TIMBRO_TEST_SOURCE_CREDENTIAL",
        })
        move = self._invoice(timbro_external_fiscal_number="E320000000001")
        with patch.dict(os.environ, {"TIMBRO_TEST_SOURCE_CREDENTIAL": "source-live"}):
            with self.assertRaisesRegex(UserError, "fiscal readiness"):
                move.action_post()
            self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
                "timbro_fiscal_readiness_state": "ready",
            })
            move.action_post()
        self.assertEqual(move.state, "posted")

    def test_connection_requires_system_administrator_and_reuses_active_attempt(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "vat": "101234567",
            "timbro_origin": "https://api.timbro.dev",
            "timbro_credential_parameter": "TIMBRO_TEST_SOURCE_CREDENTIAL",
            "timbro_connection_state": "not_configured",
            "timbro_fiscal_readiness_state": "not_ready",
            "timbro_source_connection_id": False,
        })
        Attempt = self.env["l10n_do_timbro.connection_attempt"]
        credential = SOURCE_TEST_CREDENTIAL
        with patch.dict(os.environ, {"TIMBRO_TEST_SOURCE_CREDENTIAL": credential}):
            first = Attempt._start_for_company(self.company, process=False)
            self.assertEqual(Attempt._start_for_company(self.company, process=False), first)
        with self.assertRaises(AccessError):
            Attempt.with_user(self.account_user)._start_for_company(self.company, process=False)
        with self.assertRaises(UserError):
            self.company.write({"vat": "101234568"})

        first.action_cancel()
        self.assertEqual(first.state, "cancelled")
        self.assertEqual(self.company.timbro_connection_state, "not_configured")
        self.assertFalse(first.active_company_key)
        self.assertFalse(first.credential_key_id)
        self.assertFalse(first.credential_secret_sha256)
        for kind in ("polling_secret",):
            self.assertFalse(first._secret(kind))
        self.company.write({"vat": "101234568"})

    def test_connection_attempt_keeps_company_audit_on_delete(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "vat": "101234567",
            "timbro_origin": "https://api.timbro.dev",
            "timbro_credential_parameter": "TIMBRO_TEST_SOURCE_CREDENTIAL",
            "timbro_connection_state": "not_configured",
            "timbro_fiscal_readiness_state": "not_ready",
        })
        with patch.dict(os.environ, {"TIMBRO_TEST_SOURCE_CREDENTIAL": SOURCE_TEST_CREDENTIAL}):
            attempt = self.env["l10n_do_timbro.connection_attempt"]._start_for_company(
                self.company, process=False
            )
        self.assertEqual(
            self.env["l10n_do_timbro.connection_attempt"]._fields["company_id"].ondelete,
            "restrict",
        )
        with self.assertRaises(IntegrityError):
            self.company.unlink()
        self.assertTrue(attempt.exists())

    def test_source_credential_reads_the_named_environment_variable(self):
        self.company.write({"timbro_credential_parameter": "TIMBRO_MISSING_CREDENTIAL"})
        self.assertFalse(self.company._timbro_source_credential())
        with patch.dict(os.environ, {"TIMBRO_MISSING_CREDENTIAL": "environment-credential"}):
            self.assertEqual(self.company._timbro_source_credential(), "environment-credential")

    def test_connection_requires_a_deployment_credential_variable_name(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "vat": "101234567",
            "timbro_origin": "https://api.timbro.dev",
            "timbro_credential_parameter": "   ",
        })
        with self.assertRaisesRegex(ValidationError, "deployment credential environment variable"):
            self.env["l10n_do_timbro.connection_attempt"]._start_for_company(
                self.company, process=False
            )

    def test_connection_rejects_a_malformed_deployment_credential(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "vat": "101234567",
            "timbro_origin": "https://api.timbro.dev",
            "timbro_credential_parameter": "TIMBRO_TEST_SOURCE_CREDENTIAL",
        })
        with patch.dict(os.environ, {"TIMBRO_TEST_SOURCE_CREDENTIAL": "database-credential-that-is-not-used"}):
            with self.assertRaisesRegex(ValidationError, "invalid"):
                self.env["l10n_do_timbro.connection_attempt"]._start_for_company(
                    self.company, process=False
                )

    def test_post_maps_discounted_tax_inclusive_line_and_recovers_same_source_coordinate(self):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])
        self.assertEqual(len(row), 1)
        payload = __import__("json").loads(row.payload_json)
        self.assertEqual(payload["document"]["snapshot"]["lines"][0]["unit_price"], "106.2000")
        self.assertEqual(payload["id"], move.timbro_source_id)
        self.assertEqual(payload["version"], move.timbro_source_version)
        move._timbro_enqueue_issue()
        self.assertEqual(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", move.id)]), 1)

    def test_explicit_foreign_fiscal_identity_survives_missing_country(self):
        partner = self.env["res.partner"].create({
            "name": "Checkout foreign buyer",
            "vat": "FOREIGN-123",
            "timbro_fiscal_identity_kind": "foreign",
        })
        move = self._invoice(partner=partner)
        buyer = move._timbro_buyer_snapshot(partner)
        self.assertEqual(buyer["identity_kind"], "foreign")
        self.assertEqual(buyer["foreign_identifier"], "FOREIGN-123")

    def test_post_maps_e44_complete_intent_with_explicit_eligibility(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "vat": "131793916", "timbro_commercial_name": "Issuer", "timbro_municipality_code": "010101",
            "timbro_province_code": "010000", "timbro_seller_code": "SELLER", "timbro_sales_zone": "ZONE",
            "phone": "809-555-0100", "email": "issuer@example.com", "website": "https://issuer.example",
        })
        exempt_tax = self.env["account.tax"].create({
            "name": "Timbro E44 exempt", "amount": 0, "amount_type": "percent", "type_tax_use": "sale",
            "company_id": self.company.id, "timbro_tax_treatment": "exempt",
        })
        additional_tax = self.env["account.tax"].create({
            "name": "Timbro E44 code 001", "amount": 0, "amount_type": "percent", "type_tax_use": "sale",
            "company_id": self.company.id, "timbro_special_regime_additional_code": "001",
        })
        partner = self.env["res.partner"].create({"name": "Special regime buyer", "vat": "101010101"})
        move = self._invoice(
            document_type="44", partner=partner,
            timbro_special_regime_basis_kind="special_law",
            timbro_special_regime_authority_reference="Ley 8-90",
            invoice_line_ids=[(0, 0, {
                "name": "Exempt service", "account_id": self.income.id, "quantity": 1,
                "price_unit": 100, "tax_ids": [(6, 0, (exempt_tax | additional_tax).ids)],
            })],
        )
        move.action_post()
        payload = __import__("json").loads(self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1).payload_json)
        self.assertEqual(payload["document"]["kind"], "type44")
        self.assertEqual(payload["document"]["snapshot"]["lines"][0]["additional_tax_codes"], ["001"])
        self.assertEqual(payload["document"]["snapshot"]["caller_declared_eligibility"]["authority_reference"], "Ley 8-90")

    def test_post_maps_e46_foreign_customer_and_export_eligibility(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "vat": "131793916", "timbro_commercial_name": "Issuer", "timbro_municipality_code": "010101",
            "timbro_province_code": "010000", "timbro_seller_code": "SELLER", "timbro_sales_zone": "ZONE",
            "phone": "809-555-0100", "email": "issuer@example.com", "website": "https://issuer.example",
        })
        zero_tax = self.env["account.tax"].create({
            "name": "Timbro E46 zero", "amount": 0, "amount_type": "percent", "type_tax_use": "sale",
            "company_id": self.company.id, "timbro_tax_treatment": "zero_rated",
        })
        country = self.env["res.country"].search([("code", "=", "US")], limit=1)
        partner = self.env["res.partner"].create({"name": "Export customer", "vat": "US-TAX-46", "country_id": country.id})
        move = self._invoice(
            document_type="46", partner=partner,
            timbro_exporter_kind="national_exporter",
            timbro_export_authority_reference="RNC 131793916",
            invoice_line_ids=[(0, 0, {
                "name": "Exported good", "account_id": self.income.id, "quantity": 2,
                "price_unit": 500, "tax_ids": [(6, 0, zero_tax.ids)],
            })],
        )
        move.action_post()
        payload = __import__("json").loads(self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1).payload_json)
        self.assertEqual(payload["document"]["kind"], "type46")
        self.assertEqual(payload["document"]["snapshot"]["export_customer"]["identity_kind"], "foreign")
        self.assertEqual(payload["document"]["snapshot"]["export_eligibility"]["exporter_kind"], "national_exporter")

    def test_legal_tip_tax_is_separate_and_reconciles_posted_totals(self):
        legal_tip_tax = self.env["account.tax"].create({
            "name": "Timbro legal tip",
            "amount": 10,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "price_include": False,
            "company_id": self.company.id,
            "timbro_additional_tax": "legal_tip",
        })
        move = self._invoice(invoice_line_ids=[(0, 0, {
            "name": "Coffee",
            "account_id": self.income.id,
            "quantity": 1,
            "price_unit": 100,
            "discount": 10,
            "tax_ids": [(6, 0, (self.tax | legal_tip_tax).ids)],
        })])
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        sale = __import__("json").loads(row.payload_json)["document"]["snapshot"]
        self.assertEqual(sale["lines"][0]["unit_price"], "106.2000")
        self.assertEqual(sale["lines"][0]["additional_tax_codes"], ["001"])
        self.assertNotIn("declared_totals", sale)

    def test_legal_tip_foreign_currency_is_rejected(self):
        legal_tip_tax = self.env["account.tax"].create({
            "name": "Timbro legal tip foreign",
            "amount": 10,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "price_include": False,
            "company_id": self.company.id,
            "timbro_additional_tax": "legal_tip",
        })
        usd = self.env["res.currency"].search([("name", "=", "USD")], limit=1)
        move = self._invoice(currency_id=usd.id, invoice_line_ids=[(0, 0, {
            "name": "Coffee",
            "account_id": self.income.id,
            "quantity": 1,
            "price_unit": 100,
            "tax_ids": [(6, 0, (self.tax | legal_tip_tax).ids)],
        })])
        with self.assertRaises(UserError):
            move.action_post()

    def test_legal_tip_on_exempt_line_reconciles_without_itbis(self):
        exempt_tax = self.env["account.tax"].create({
            "name": "Timbro exempt",
            "amount": 0,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "price_include": False,
            "company_id": self.company.id,
            "timbro_tax_treatment": "exempt",
        })
        legal_tip_tax = self.env["account.tax"].create({
            "name": "Timbro legal tip exempt",
            "amount": 10,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "price_include": False,
            "company_id": self.company.id,
            "timbro_additional_tax": "legal_tip",
        })
        move = self._invoice(invoice_line_ids=[(0, 0, {
            "name": "Exempt water",
            "account_id": self.income.id,
            "quantity": 1,
            "price_unit": 100,
            "discount": 10,
            "tax_ids": [(6, 0, (exempt_tax | legal_tip_tax).ids)],
        })])
        move.action_post()
        payload = __import__("json").loads(self.env["l10n_do_timbro.outbox"].search(
            [("move_id", "=", move.id)], limit=1
        ).payload_json)
        sale = payload["document"]["snapshot"]
        self.assertEqual(sale["lines"][0]["unit_price"], "90.0000")
        self.assertEqual(sale["lines"][0]["billing_indicator"], "4")
        self.assertNotIn("declared_totals", sale)
        self.assertAlmostEqual(move.amount_tax, 9.0, places=2)
        self.assertAlmostEqual(move.amount_total, 99.0, places=2)

    def test_external_sequence_expiry_is_sent_for_required_document_family(self):
        self.company.timbro_numbering_mode = "external"
        partner = self.env["res.partner"].create({"name": "Taxpayer expiry", "vat": "101010101"})
        move = self._invoice(
            document_type="31",
            partner=partner,
            timbro_external_fiscal_number="E319100000001",
            timbro_external_sequence_expires_on="2028-12-31",
        )
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        instruction = __import__("json").loads(row.payload_json)["numbering_instruction"]
        self.assertEqual(instruction["sequence_expires_on"], "31-12-2028")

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
        payload = __import__("json").loads(self.env["l10n_do_timbro.outbox"].search(
            [("move_id", "=", move.id)], limit=1
        ).payload_json)
        self.assertEqual(payload["numbering_instruction"], {"kind": "central_assignment"})
        self.assertEqual(move.timbro_external_fiscal_number, "E319100000002")
        self.assertEqual(str(move.timbro_external_sequence_expires_on), "2028-12-31")

        stale_expiry = self._invoice(timbro_external_sequence_expires_on="2029-12-31")
        stale_expiry.action_post()
        stale_payload = __import__("json").loads(self.env["l10n_do_timbro.outbox"].search(
            [("move_id", "=", stale_expiry.id)], limit=1
        ).payload_json)
        self.assertEqual(stale_payload["numbering_instruction"], {"kind": "central_assignment"})

    def test_non_billable_line_is_excluded_from_declared_billable_totals(self):
        non_billable_tax = self.env["account.tax"].create({
            "name": "Timbro non-billable",
            "amount": 0,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "price_include": False,
            "company_id": self.company.id,
            "timbro_tax_treatment": "non_billable",
        })
        move = self._invoice(invoice_line_ids=[(0, 0, {
            "name": "Deposit",
            "account_id": self.income.id,
            "quantity": 1,
            "price_unit": 50,
            "discount": 10,
            "tax_ids": [(6, 0, non_billable_tax.ids)],
        })])
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        sale = __import__("json").loads(row.payload_json)["document"]["snapshot"]
        self.assertEqual(sale["lines"][0]["billing_indicator"], "0")

    def test_supported_document_families_and_adjustment_reference(self):
        partner = self.env["res.partner"].create({"name": "Taxpayer E31", "vat": "101010101"})
        e31 = self._invoice(document_type="31", partner=partner)
        e31.action_post()
        e31_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", e31.id)], limit=1)
        self.assertEqual(__import__("json").loads(e31_row.payload_json)["document"]["kind"], "type31")

        e45 = self._invoice(
            document_type="45", partner=partner,
            timbro_government_entity_kind="central_government",
            timbro_government_authority_reference="AUTH-45",
        )
        e45.action_post()
        e45_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", e45.id)], limit=1)
        self.assertEqual(__import__("json").loads(e45_row.payload_json)["document"]["kind"], "type45")

        e31.sudo().with_context(l10n_do_timbro_internal_projection=True).write({
            "timbro_operation_id": "11111111-1111-1111-1111-111111111111",
            "timbro_operation_status": "accepted",
            "timbro_fiscal_number": "E310000000001",
        })
        credit = self._invoice(
            document_type="34", move_type="out_refund", partner=partner,
            reversed_entry_id=e31.id,
            timbro_adjustment_reason="Returned goods",
            timbro_adjustment_correction="correct_amounts",
        )
        credit.action_post()
        credit_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", credit.id)], limit=1)
        credit_request = __import__("json").loads(credit_row.payload_json)
        self.assertEqual(credit_request["action"]["kind"], "credit_note")
        self.assertEqual(credit_request["action"]["affected_fiscal_operation_id"], e31.timbro_operation_id)
        self.assertEqual(credit_request["document"]["kind"], "type34")

        debit = self._invoice(
            document_type="33", partner=partner,
            debit_origin_id=e31.id,
            timbro_adjustment_reason="Additional charge",
            timbro_adjustment_correction="correct_amounts",
        )
        debit.action_post()
        debit_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", debit.id)], limit=1)
        debit_request = __import__("json").loads(debit_row.payload_json)
        self.assertEqual(debit_request["action"]["kind"], "debit_note")
        self.assertEqual(debit_request["action"]["affected_fiscal_operation_id"], e31.timbro_operation_id)

        nonzero_text_credit = self._invoice(
            document_type="34", move_type="out_refund", partner=partner,
            reversed_entry_id=e31.id,
            timbro_adjustment_reason="Correct description",
            timbro_adjustment_correction="correct_text",
        )
        nonzero_text_credit.action_post()
        text_credit_row = self.env["l10n_do_timbro.outbox"].search(
            [("move_id", "=", nonzero_text_credit.id)], limit=1
        )
        self.assertEqual(
            __import__("json").loads(text_credit_row.payload_json)["action"]["correction"],
            "correct_text",
        )

        for document_type in ("44", "46"):
            unsupported = self._invoice(document_type=document_type, partner=partner)
            with self.assertRaises(UserError):
                unsupported.action_post()

    def test_credit_notes_reference_special_regime_and_export_sales(self):
        exempt_tax = self.env["account.tax"].create({
            "name": "Timbro exempt adjustment family",
            "amount": 0,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "price_include": False,
            "company_id": self.company.id,
            "timbro_tax_treatment": "exempt",
        })
        original_line = [(0, 0, {
            "name": "Exempt service",
            "account_id": self.income.id,
            "quantity": 1,
            "price_unit": 100,
            "tax_ids": [(6, 0, exempt_tax.ids)],
        })]
        cases = (
            (
                "44",
                self.env["res.partner"].create({
                    "name": "Foreign diplomat",
                    "vat": "PASSPORT-44",
                    "timbro_fiscal_identity_kind": "foreign",
                    "timbro_e44_buyer_kind": "foreign_diplomat",
                }),
                {
                    "timbro_special_regime_basis_kind": "special_law",
                    "timbro_special_regime_authority_reference": "LAW-44",
                },
            ),
            (
                "46",
                self.env["res.partner"].create({
                    "name": "Foreign export customer",
                    "vat": "PASSPORT-46",
                    "timbro_fiscal_identity_kind": "foreign",
                }),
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
                invoice_line_ids=original_line,
                **original_values,
            )
            original.action_post()
            operation_id = f"00000000-0000-4000-8000-{index:012d}"
            original.sudo().with_context(l10n_do_timbro_internal_projection=True).write({
                "timbro_operation_id": operation_id,
                "timbro_operation_status": "accepted",
                "timbro_fiscal_number": f"E{document_type}{index:010d}",
            })
            note = self._invoice(
                document_type="34",
                move_type="out_refund",
                partner=partner,
                reversed_entry_id=original.id,
                invoice_line_ids=original_line,
                timbro_adjustment_reason="Returned service",
                timbro_adjustment_correction="correct_amounts",
            )
            note.action_post()
            request = __import__("json").loads(
                self.env["l10n_do_timbro.outbox"].search(
                    [("move_id", "=", note.id)], limit=1
                ).payload_json
            )
            self.assertEqual(request["action"]["affected_fiscal_operation_id"], operation_id)
            self.assertEqual(request["document"]["snapshot"]["buyer"]["identity_kind"], "foreign")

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
            "id": f"odoo:{company_two.id}:sandbox:account.move:{move_two.id}",
            "version": "v1", "document": {"private": "company-two"},
        }
        self.env["l10n_do_timbro.outbox"].sudo()._create_from_move(move_two, request)
        visible = self.env["l10n_do_timbro.outbox"].with_user(self.account_user).with_context(
            allowed_company_ids=[self.company.id]
        ).search([])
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

    def _projection(self, operation_id, outcome, signed_status, printed_status):
        fixture_numbers = {
            "op-pending": 8000000001,
            "op-ready": 8000000002,
            "op-unavailable": 8000000003,
            "op-stale": 8000000004,
        }
        fiscal_number = f"E32{fixture_numbers.get(operation_id, 8000000099):010d}"
        signed_document = {"status": signed_status}
        if signed_status == "ready":
            signed_document.update({
                "artifact_id": "00000000-0000-4000-8000-000000000001",
                "artifact_kind": "signed_complete_document",
                "byte_length": 8,
                "created_at": "2026-09-11T15:30:00Z",
                "media_type": "application/xml",
                "sha256": "a" * 64,
            })
        printed_representation = {"status": printed_status}
        if printed_status == "pending":
            printed_representation["stage"] = "rendering"
        elif printed_status == "ready":
            printed_representation.update({
                "artifact_id": "00000000-0000-4000-8000-000000000002",
                "byte_length": 120,
                "created_at": "2026-09-11T15:30:00Z",
                "fiscal_identity": {"document_type": "32", "fiscal_number": fiscal_number},
                "fiscal_operation_id": "00000000-0000-4000-8000-000000000003",
                "media_type": "application/pdf",
                "page_count": 1,
                "pagination_plan_sha256": "c" * 64,
                "pdf_sha256": "b" * 64,
                "profile_identity": {"profile": "a4", "profile_version": "a4.v1"},
                "renderer_identity": "odoo-test-renderer",
                "signed_source_sha256": "a" * 64,
            })
        elif printed_status == "unavailable":
            printed_representation.update({
                "profile": "a4",
                "result_code": "renderer_failed",
            })
        return {
            "id": operation_id,
            "outcome": {
                "outcome": outcome,
                "fiscal_identity": {"document_type": "32", "fiscal_number": fiscal_number},
            },
            "accepted_at": "2026-09-11T15:30:00Z" if outcome in {"accepted", "accepted_with_findings"} else None,
            "signed_document": signed_document,
            "printed_representation": printed_representation,
            "diagnostics": [],
        }

    def _process_projection(self, projection):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        row.sudo().with_context(timbro_internal_outbox=True).write({"state": "processing", "lease_token": projection["id"]})

        class FakeClient:
            def issue(self, payload):
                return projection

            def get(self, operation_id):
                return projection

            def artifact(self, operation_id, kind):
                is_pdf = kind == "printed_representation"
                return TimbroArtifact(
                    artifact_id=f"artifact-{operation_id}-{kind}",
                    content=b"%PDF-1.7" if is_pdf else b"<signed/>",
                    media_type="application/pdf" if is_pdf else "application/xml",
                    sha256="b" * 64 if is_pdf else "a" * 64,
                    byte_length=8,
                )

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
        self.assertEqual(ready_move.timbro_artifact_archive_status, "ready")
        self.assertEqual(ready_move.timbro_artifact_attachment_count, 2)

        unavailable_move, unavailable_row = self._process_projection(self._projection("op-unavailable", "accepted", "ready", "unavailable"))
        self.assertEqual(unavailable_row.state, "retry")
        self.assertEqual(unavailable_row.last_error_code, "artifact_unavailable")
        self.assertEqual(unavailable_move.timbro_printed_representation_result_code, "renderer_failed")
        self.assertEqual(unavailable_move.timbro_artifact_archive_status, "action_required")
        self.assertEqual(unavailable_move.timbro_artifact_attachment_count, 1)

    def test_accepted_projection_requires_stable_acceptance_identity(self):
        incomplete = self._projection("op-missing-time", "accepted", "ready", "ready")
        incomplete.pop("accepted_at")
        move, row = self._process_projection(incomplete)
        self.assertEqual(row.state, "blocked")
        self.assertEqual(row.last_error_code, "fiscal_identity_missing")
        self.assertEqual(move.timbro_operation_status, "queued")

        move, row = self._process_projection(
            self._projection("op-stable-time", "accepted", "ready", "ready")
        )
        changed = self._projection("op-stable-time", "accepted", "ready", "ready")
        changed["accepted_at"] = "2026-09-11T15:31:00Z"
        with self.assertRaisesRegex(TimbroHttpError, "immutable acceptance time"):
            row._apply_projection(changed)

    def test_artifact_attachment_creation_is_idempotent_and_company_scoped(self):
        move = self._invoice()
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)], limit=1)
        artifact = TimbroArtifact(
            artifact_id="artifact-idempotent",
            content=b"<signed/>",
            media_type="application/xml",
            sha256="a" * 64,
            byte_length=8,
        )
        first = row._create_artifact_attachment(artifact, "op-idempotent", "signed_complete_document")
        second = row._create_artifact_attachment(artifact, "op-idempotent", "signed_complete_document")
        self.assertEqual(first, second)
        self.assertEqual(self.env["ir.attachment"].search_count([
            ("company_id", "=", self.company.id),
            ("res_model", "=", "account.move"),
            ("res_id", "=", move.id),
            ("timbro_artifact_id", "=", "artifact-idempotent"),
        ]), 1)

        changed = TimbroArtifact(
            artifact_id=artifact.artifact_id,
            content=b"<changed/>",
            media_type="application/xml",
            sha256="b" * 64,
            byte_length=10,
        )
        with self.assertRaises(TimbroHttpError) as raised:
            row._create_artifact_attachment(
                changed,
                "op-idempotent",
                "signed_complete_document",
            )
        self.assertEqual(raised.exception.code, "artifact_identity_conflict")

    def test_partial_artifact_retry_reuses_archived_sibling(self):
        move, row = self._process_projection(self._projection("op-partial", "accepted", "ready", "pending"))
        self.assertEqual(row.state, "retry")
        self.assertEqual(move.timbro_artifact_attachment_count, 1)
        complete = self._projection("op-partial", "accepted", "ready", "ready")
        row.sudo().with_context(timbro_internal_outbox=True).write({
            "state": "processing", "lease_token": "partial-retry-token",
        })
        calls = []

        class FakeClient:
            def get(self, operation_id):
                return complete

            def artifact(self, operation_id, kind):
                calls.append(kind)
                return TimbroArtifact(
                    artifact_id="artifact-op-partial-printed_representation",
                    content=b"%PDF-1.7",
                    media_type="application/pdf",
                    sha256="b" * 64,
                    byte_length=8,
                )

        with patch.object(type(row), "_client", return_value=FakeClient()):
            row._process_claimed()
        move.invalidate_recordset()
        row.invalidate_recordset()
        self.assertEqual(calls, ["printed_representation"])
        self.assertEqual(row.state, "succeeded")
        self.assertEqual(move.timbro_artifact_attachment_count, 2)

    def test_remote_artifact_identity_conflict_is_actionable_and_does_not_attach(self):
        first_move = self._invoice()
        first_move.action_post()
        first_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", first_move.id)], limit=1)
        shared = TimbroArtifact(
            artifact_id="artifact-shared",
            content=b"<signed/>",
            media_type="application/xml",
            sha256="a" * 64,
            byte_length=8,
        )
        first_row._create_artifact_attachment(shared, "op-first", "signed_complete_document")

        second_move = self._invoice()
        second_move.action_post()
        second_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", second_move.id)], limit=1)
        projection = self._projection("op-second", "accepted", "ready", "pending")
        second_row.sudo().with_context(timbro_internal_outbox=True).write({
            "state": "processing", "lease_token": "conflict-token",
        })

        class FakeClient:
            def issue(self, payload):
                return projection

            def get(self, operation_id):
                return projection

            def artifact(self, operation_id, kind):
                return shared

        with patch.object(type(second_row), "_client", return_value=FakeClient()):
            second_row._process_claimed()
        second_row.invalidate_recordset()
        second_move.invalidate_recordset()
        self.assertEqual(second_row.state, "blocked")
        self.assertEqual(second_row.last_error_code, "artifact_identity_conflict")
        self.assertEqual(second_move.timbro_artifact_archive_status, "action_required")
        self.assertEqual(second_move.timbro_artifact_attachment_count, 0)
        self.assertEqual(second_move.timbro_operation_id, "op-second")

    def test_ordinary_attachment_cannot_gain_timbro_provenance(self):
        attachment = self.env["ir.attachment"].create({
            "name": "ordinary.txt",
            "type": "binary",
            "datas": "b3JkaW5hcnk=",
            "mimetype": "text/plain",
            "company_id": self.company.id,
        })
        with self.assertRaises(AccessError):
            attachment.write({
                "timbro_artifact_id": "forged-artifact",
                "timbro_artifact_kind": "signed_complete_document",
                "timbro_artifact_sha256": "a" * 64,
                "timbro_operation_id": "forged-operation",
            })
        attachment.invalidate_recordset()
        self.assertFalse(attachment.timbro_artifact_id)

    def test_concurrent_artifact_identity_conflict_is_actionable(self):
        first_move = self._invoice()
        first_move.action_post()
        first_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", first_move.id)], limit=1)
        artifact = TimbroArtifact(
            artifact_id="artifact-concurrent",
            content=b"<signed/>",
            media_type="application/xml",
            sha256="c" * 64,
            byte_length=8,
        )
        first_row._create_artifact_attachment(artifact, "op-first", "signed_complete_document")

        second_move = self._invoice()
        second_move.action_post()
        second_row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", second_move.id)], limit=1)
        Attachment = self.env["ir.attachment"].sudo()
        identity_domain = [
            ("company_id", "=", self.company.id),
            ("timbro_artifact_id", "=", artifact.artifact_id),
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

        with patch.object(type(Attachment), "search", side_effect=search), patch.object(
            type(Attachment), "create", side_effect=IntegrityError("concurrent identity insert")
        ):
            with self.assertRaises(TimbroHttpError) as raised:
                second_row._create_artifact_attachment(artifact, "op-second", "signed_complete_document")
        self.assertEqual(raised.exception.code, "artifact_identity_conflict")
        self.assertGreaterEqual(identity_searches, 2)
        self.assertEqual(second_move.timbro_artifact_attachment_count, 0)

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
            def issue(self, payload):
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

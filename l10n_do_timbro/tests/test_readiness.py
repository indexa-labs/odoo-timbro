import os
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, tagged

from ..models.readiness_projection import DOCUMENT_TYPES


SOURCE_ID = "11111111-1111-4111-8111-111111111111"
ISSUER_ID = "22222222-2222-4222-8222-222222222222"
SOURCE_TEST_CREDENTIAL = (
    "tmb_sandbox_MDEyMzQ1Njc4OWFiY2RlZg."
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY"
)


def numbering_readiness(*, ready=("32",)):
    documents = {}
    for document_type in DOCUMENT_TYPES:
        if document_type in ready:
            documents[f"e{document_type}"] = {
                "document_type": document_type,
                "status": "ready",
                "selected": {
                    "authorization_id": f"authorization-e{document_type}",
                    "state": "active",
                    "starts_at": "1",
                    "ends_at": "10000",
                    "verified_next_unused": {"kind": "sequence", "sequence": "17"},
                    "next_available_sequence": "17",
                    "remaining_capacity": 9984,
                    "expires_on": "31-12-2028",
                },
                "unavailable_reason": None,
            }
        else:
            documents[f"e{document_type}"] = {
                "document_type": document_type,
                "status": "action_required",
                "selected": None,
                "unavailable_reason": "authorization_missing",
            }
    return {
        "object": "fiscal_number_authorization_readiness",
        "source_connection_id": SOURCE_ID,
        "legal_issuer_id": ISSUER_ID,
        "environment": "sandbox",
        "effective_on": "2026-09-11",
        "documents": documents,
    }


def custody_readiness(status="ready"):
    return {
        "organization_id": "33333333-3333-4333-8333-333333333333",
        "legal_issuer_id": ISSUER_ID,
        "environment": "sandbox",
        "status": status,
    }


@tagged("post_install", "-at_install")
class TimbroReadinessTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.write({
            "vat": "131793916",
            "timbro_origin": "https://api.timbro.dev",
            "timbro_environment": "sandbox",
            "timbro_credential_parameter": "TIMBRO_TEST_SOURCE_CREDENTIAL",
        })
        cls._previous_test_credential = os.environ.get("TIMBRO_TEST_SOURCE_CREDENTIAL")
        os.environ["TIMBRO_TEST_SOURCE_CREDENTIAL"] = SOURCE_TEST_CREDENTIAL
        cls.user = cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Timbro readiness reader",
            "login": "timbro-readiness-reader",
            "company_id": cls.company.id,
            "company_ids": [Command.set(cls.company.ids)],
            "group_ids": [Command.set([cls.env.ref("l10n_do_timbro.group_timbro_manager").id])],
        })

    @classmethod
    def tearDownClass(cls):
        if cls._previous_test_credential is None:
            os.environ.pop("TIMBRO_TEST_SOURCE_CREDENTIAL", None)
        else:
            os.environ["TIMBRO_TEST_SOURCE_CREDENTIAL"] = cls._previous_test_credential
        super().tearDownClass()

    def _connect(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "timbro_source_connection_id": SOURCE_ID,
            "timbro_connection_state": "connected",
        })

    def test_refresh_projects_partial_then_complete_readiness_without_duplicate_rows(self):
        self._connect()

        class FakeClient:
            def numbering_readiness(self):
                return numbering_readiness()

            def certificate_custody_readiness(self):
                return custody_readiness()

        with patch.object(type(self.company), "_timbro_readiness_client", return_value=FakeClient()):
            action = self.company.action_timbro_refresh_readiness()
        self.company.invalidate_recordset()
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(self.company.timbro_fiscal_readiness_state, "partial")
        self.assertEqual(self.company.timbro_custody_readiness_state, "ready")
        self.assertEqual(self.company.timbro_legal_issuer_id, ISSUER_ID)
        self.assertEqual(len(self.company.timbro_numbering_readiness_ids), 10)
        self.assertEqual(
            self.company.timbro_numbering_readiness_ids.filtered(
                lambda row: row.document_type == "32"
            ).next_available_sequence,
            "17",
        )

        class AllReadyClient(FakeClient):
            def numbering_readiness(self):
                return numbering_readiness(ready=DOCUMENT_TYPES)

        with patch.object(type(self.company), "_timbro_readiness_client", return_value=AllReadyClient()):
            self.company.action_timbro_refresh_readiness()
        self.company.invalidate_recordset()
        self.assertEqual(self.company.timbro_fiscal_readiness_state, "ready")
        self.assertEqual(len(self.company.timbro_numbering_readiness_ids), 10)

    def test_external_numbering_does_not_require_central_ranges(self):
        self._connect()
        self.company.timbro_numbering_mode = "external"

        class ExternalClient:
            def numbering_readiness(self):
                return numbering_readiness(ready=())

            def certificate_custody_readiness(self):
                return custody_readiness()

        with patch.object(type(self.company), "_timbro_readiness_client", return_value=ExternalClient()):
            self.company.action_timbro_refresh_readiness()
        self.company.invalidate_recordset()
        self.assertEqual(self.company.timbro_fiscal_readiness_state, "ready")
        self.assertIn("numeración externa", self.company.timbro_readiness_message)
        self.assertEqual(len(self.company.timbro_numbering_readiness_ids), 10)

    def test_readiness_cache_is_connector_owned(self):
        self._connect()
        Readiness = self.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(
            l10n_do_timbro_readiness_internal=True
        )
        row = Readiness.create({
            "company_id": self.company.id,
            "document_type": "32",
            "status": "unknown",
        })
        with self.assertRaises(AccessError):
            row.with_user(self.user).write({"status": "ready"})

    def test_workspace_numbering_link_comes_from_validated_connection_origin(self):
        attempt = self.env["l10n_do_timbro.connection_attempt"]._start_for_company(
            self.company, process=False
        )
        attempt.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "state": "connected",
            "source_connection_id": SOURCE_ID,
            "verification_uri": "https://app.timbro.dev/onboarding/direct-connection?user_code=SECRET",
            "active_company_key": False,
        })
        self._connect()
        action = self.company.action_timbro_manage_numbering()
        self.assertEqual(action["url"], "https://app.timbro.dev/onboarding/numeracion")
        self.assertNotIn("SECRET", action["url"])

    def test_invalid_remote_identity_does_not_replace_a_previous_cache(self):
        self._connect()
        Readiness = self.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(
            l10n_do_timbro_readiness_internal=True
        )
        row = Readiness.create({
            "company_id": self.company.id,
            "document_type": "32",
            "status": "ready",
            "next_available_sequence": "8",
        })
        invalid = numbering_readiness()
        invalid["source_connection_id"] = "another-source"

        class FakeClient:
            def numbering_readiness(self):
                return invalid

            def certificate_custody_readiness(self):
                return custody_readiness()

        with patch.object(type(self.company), "_timbro_readiness_client", return_value=FakeClient()):
            with self.assertRaises(UserError):
                self.company.action_timbro_refresh_readiness()
        row.invalidate_recordset()
        self.assertEqual(row.next_available_sequence, "8")

    def test_replacing_source_connection_clears_remote_readiness_cache(self):
        self._connect()
        Readiness = self.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(
            l10n_do_timbro_readiness_internal=True
        )
        Readiness.create({
            "company_id": self.company.id,
            "document_type": "32",
            "status": "ready",
        })
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "timbro_source_connection_id": "44444444-4444-4444-8444-444444444444",
        })
        self.company.invalidate_recordset()
        self.assertFalse(self.company.timbro_numbering_readiness_ids)
        self.assertFalse(self.company.timbro_legal_issuer_id)
        self.assertEqual(self.company.timbro_custody_readiness_state, "unknown")
        self.assertEqual(self.company.timbro_fiscal_readiness_state, "not_ready")

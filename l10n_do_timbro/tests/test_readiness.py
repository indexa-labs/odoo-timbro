from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, tagged

from .common import ISSUER_ID, connect_timbro, custody_readiness, numbering_readiness


@tagged("post_install", "-at_install")
class TimbroReadinessTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.write({"vat": "131793916"})
        cls.user = (
            cls.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Timbro readiness reader",
                    "login": "timbro-readiness-reader",
                    "company_id": cls.company.id,
                    "company_ids": [Command.set(cls.company.ids)],
                    "group_ids": [Command.set([cls.env.ref("account.group_account_manager").id])],
                }
            )
        )

    def _connect(self):
        connect_timbro(self.company)

    def test_refresh_lists_ready_types_and_requires_action_when_none_is_ready(self):
        self._connect()

        class FakeClient:
            def numbering_readiness(self):
                return numbering_readiness(ready=("31", "32"))

            def certificate_custody_readiness(self):
                return custody_readiness()

        with patch.object(type(self.company), "_timbro_new_client", return_value=FakeClient()):
            action = self.company.action_timbro_refresh_readiness()
        self.company.invalidate_recordset()
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(self.company.timbro_fiscal_readiness_state, "ready")
        self.assertEqual(
            self.company.timbro_readiness_message,
            "Puedes emitir: Factura de Crédito Fiscal (E31), Factura de Consumo (E32)",
        )
        self.assertEqual(self.company.timbro_custody_readiness_state, "ready")
        self.assertEqual(self.company.timbro_legal_issuer_id, ISSUER_ID)
        self.assertEqual(len(self.company.timbro_numbering_readiness_ids), 10)
        self.assertEqual(
            self.company.timbro_numbering_readiness_ids.filtered(
                lambda row: row.document_type == "32"
            ).next_available_sequence,
            "17",
        )

        class NoneReadyClient(FakeClient):
            def numbering_readiness(self):
                return numbering_readiness(ready=())

        with patch.object(type(self.company), "_timbro_new_client", return_value=NoneReadyClient()):
            self.company.action_timbro_refresh_readiness()
        self.company.invalidate_recordset()
        self.assertEqual(self.company.timbro_fiscal_readiness_state, "action_required")
        self.assertEqual(len(self.company.timbro_numbering_readiness_ids), 10)

    def test_external_numbering_does_not_require_central_ranges(self):
        self._connect()
        self.company.timbro_numbering_mode = "external"

        class ExternalClient:
            def numbering_readiness(self):
                return numbering_readiness(ready=())

            def certificate_custody_readiness(self):
                return custody_readiness()

        with patch.object(type(self.company), "_timbro_new_client", return_value=ExternalClient()):
            self.company.action_timbro_refresh_readiness()
        self.company.invalidate_recordset()
        self.assertEqual(self.company.timbro_fiscal_readiness_state, "ready")
        self.assertIn("propia numeración", self.company.timbro_readiness_message)
        self.assertEqual(len(self.company.timbro_numbering_readiness_ids), 10)

    def test_readiness_cache_is_connector_owned(self):
        self._connect()
        Readiness = (
            self.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(l10n_do_timbro_readiness_internal=True)
        )
        row = Readiness.create(
            {
                "company_id": self.company.id,
                "document_type": "32",
                "status": "unknown",
            }
        )
        with self.assertRaises(AccessError):
            row.with_user(self.user).write({"status": "ready"})

    def test_invalid_remote_identity_does_not_replace_a_previous_cache(self):
        self._connect()
        Readiness = (
            self.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(l10n_do_timbro_readiness_internal=True)
        )
        row = Readiness.create(
            {
                "company_id": self.company.id,
                "document_type": "32",
                "status": "ready",
                "next_available_sequence": "8",
            }
        )
        invalid = numbering_readiness()
        invalid["source_connection_id"] = "another-source"

        class FakeClient:
            def numbering_readiness(self):
                return invalid

            def certificate_custody_readiness(self):
                return custody_readiness()

        with patch.object(type(self.company), "_timbro_new_client", return_value=FakeClient()):
            with self.assertRaises(UserError):
                self.company.action_timbro_refresh_readiness()
        row.invalidate_recordset()
        self.assertEqual(row.next_available_sequence, "8")

    def test_replacing_source_connection_clears_remote_readiness_cache(self):
        self._connect()
        Readiness = (
            self.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(l10n_do_timbro_readiness_internal=True)
        )
        Readiness.create(
            {
                "company_id": self.company.id,
                "document_type": "32",
                "status": "ready",
            }
        )
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_source_connection_id": "44444444-4444-4444-8444-444444444444",
            }
        )
        self.company.invalidate_recordset()
        self.assertFalse(self.company.timbro_numbering_readiness_ids)
        self.assertFalse(self.company.timbro_legal_issuer_id)
        self.assertEqual(self.company.timbro_custody_readiness_state, "unknown")
        self.assertEqual(self.company.timbro_fiscal_readiness_state, "unknown")

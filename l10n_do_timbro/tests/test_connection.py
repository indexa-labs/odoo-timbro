from pathlib import Path
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import config
from timbro_invoices import APIConnectionError, testing

from ..models.client import TimbroRefusal
from .common import (
    BILLING_KEY,
    ISSUER_ID,
    ISSUER_TAX_ID,
    SOURCE_ID,
    custody_readiness,
    numbering_readiness,
)

ANOTHER_BUSINESS_MESSAGE = (
    "La clave es del negocio con RNC 101850043 y tu compañía tiene el RNC 131793916. "
    "Corrige el RNC o pega una clave del negocio con RNC 131793916."
)


NEUTRALIZE_SQL = Path(__file__).parents[1] / "data" / "neutralize.sql"


class FakeTimbro:
    def __init__(self, *, error=None, numbering=None):
        self.error = error
        self.numbering = numbering or numbering_readiness(ready=("31", "32"))
        self.keys = []

    def client(self, key):
        self.keys.append(key)
        return self

    def numbering_readiness(self):
        if self.error:
            raise self.error
        return self.numbering

    def certificate_custody_readiness(self):
        return custody_readiness()


@tagged("post_install", "-at_install")
class TimbroConnectionTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        cls.company = cls.env["res.company"].create(
            {
                "name": "Colmado Timbro",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
                "vat": "131793916",
            }
        )
        cls.env.user.company_ids |= cls.company

    def _settings(self, key=BILLING_KEY):
        return (
            self.env["res.config.settings"]
            .with_company(self.company)
            .create(
                {
                    "company_id": self.company.id,
                    "timbro_billing_key": key,
                }
            )
        )

    def _connect(self, fake, key=BILLING_KEY):
        settings = self._settings(key)
        with patch.object(type(self.company), "_timbro_new_client", side_effect=fake.client):
            self.assertFalse(settings.action_timbro_connect())
        return settings

    def _refused(self, fake, key=BILLING_KEY):
        settings = self._settings(key)
        with patch.object(type(self.company), "_timbro_new_client", side_effect=fake.client):
            action = settings.action_timbro_connect()
        self.assertEqual(action["params"]["type"], "danger")
        self.env.flush_all()
        self.env.cr.execute("SELECT timbro_billing_key FROM res_config_settings WHERE id = %s", (settings.id,))
        self.assertIsNone(self.env.cr.fetchone()[0])
        return action["params"]["message"]

    def _stored_key(self):
        return self.env["l10n_do_timbro.billing_key"].sudo().search([("company_id", "=", self.company.id)])

    def test_pasted_key_connects_and_reports_ready_in_tests(self):
        fake = FakeTimbro()
        settings = self._connect(fake, key=f"  {BILLING_KEY}\n")

        self.assertEqual(fake.keys, [BILLING_KEY])
        self.assertFalse(settings.timbro_billing_key)
        self.assertEqual(self._stored_key().secret, BILLING_KEY)
        self.assertEqual(self.company.timbro_connection_state, "connected")
        self.assertEqual(self.company.timbro_source_connection_id, SOURCE_ID)
        self.assertEqual(self.company.timbro_legal_issuer_id, ISSUER_ID)
        self.assertEqual(self.company.timbro_issuer_tax_id, ISSUER_TAX_ID)
        self.assertEqual(self.company.timbro_environment, "sandbox")
        self.assertEqual(
            self.company.timbro_database_uuid,
            self.env["ir.config_parameter"].sudo().get_str("database.uuid"),
        )
        self.assertEqual(self.company.timbro_setup_state, "ready")
        self.assertEqual(self.company.timbro_setup_heading, "Listo para facturar en pruebas")
        self.assertIn("Factura de Consumo (E32)", self.company.timbro_setup_help)
        self.assertIn("TesteCF", self.company.timbro_setup_help)
        self.assertEqual(len(self.company.timbro_numbering_readiness_ids), 10)

    def test_key_is_readable_only_by_connector_code(self):
        self._connect(FakeTimbro())
        administrator = (
            self.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Administradora",
                    "login": "timbro-key-administrator",
                    "company_id": self.company.id,
                    "company_ids": [Command.set(self.company.ids)],
                    "group_ids": [Command.set([self.env.ref("base.group_system").id])],
                }
            )
        )
        with self.assertRaises(AccessError):
            self.env["l10n_do_timbro.billing_key"].with_user(administrator).search([]).read(["secret"])

    def test_malformed_key_is_refused_without_calling_timbro(self):
        fake = FakeTimbro()
        self.assertIn("Esa no es una clave de facturación completa", self._refused(fake, key="tmb_sandbox_incompleta"))
        self.assertIn(
            "Esa no es una clave de facturación completa",
            self._refused(fake, key=BILLING_KEY.replace("tmb_sandbox_", "tmb_production_")),
        )
        self.assertEqual(fake.keys, [])
        self.assertFalse(self._stored_key())
        self.assertEqual(self.company.timbro_setup_state, "not_connected")

    def test_rejected_key_is_refused(self):
        fake = FakeTimbro(error=testing.api_error(401, "api_key_invalid"))
        self.assertIn("Timbro no acepta esta clave de facturación", self._refused(fake))
        self.assertFalse(self._stored_key())
        self.assertEqual(self.company.timbro_connection_state, "not_connected")

    def test_unreachable_service_is_refused(self):
        fake = FakeTimbro(error=APIConnectionError("Timbro could not be reached"))
        self.assertIn("No pudimos comunicarnos con Timbro", self._refused(fake))
        self.assertFalse(self._stored_key())

    def test_key_for_another_environment_is_refused(self):
        numbering = numbering_readiness()
        numbering["environment"] = "production"
        self.assertEqual(
            self._refused(FakeTimbro(numbering=numbering)),
            "La clave de facturación es de otro ambiente. Escríbenos para revisarlo.",
        )
        self.assertFalse(self._stored_key())

    def test_key_for_another_business_is_refused(self):
        fake = FakeTimbro(numbering=numbering_readiness(issuer_tax_id="101850043"))
        self.assertEqual(self._refused(fake), ANOTHER_BUSINESS_MESSAGE)
        self.assertFalse(self._stored_key())
        self.assertEqual(self.company.timbro_connection_state, "not_connected")
        self.assertFalse(self.company.timbro_numbering_readiness_ids)

    def test_readiness_without_the_issuer_tax_id_is_refused(self):
        numbering = numbering_readiness()
        del numbering["issuer_tax_id"]
        self.assertEqual(
            self._refused(FakeTimbro(numbering=numbering)),
            "Timbro envió el estado de numeración sin el RNC del negocio emisor. Escríbenos para revisarlo.",
        )
        self.assertFalse(self._stored_key())

    def test_key_for_another_business_on_refresh_stops_sending(self):
        self._connect(FakeTimbro())
        fake = FakeTimbro(numbering=numbering_readiness(ready=("31", "32"), issuer_tax_id="101850043"))
        with patch.object(type(self.company), "_timbro_new_client", side_effect=fake.client):
            self.assertTrue(self.company._timbro_refresh_readiness())
        self.assertEqual(self.company.timbro_setup_state, "issuer_mismatch")
        self.assertEqual(self.company.timbro_setup_heading, "La clave de facturación es de otro negocio")
        self.assertEqual(self.company.timbro_setup_help, ANOTHER_BUSINESS_MESSAGE)
        self.assertEqual(self.company.timbro_readiness_message, ANOTHER_BUSINESS_MESSAGE)
        self.assertEqual(self.company.timbro_fiscal_readiness_state, "action_required")
        self.assertFalse(self.company._timbro_can_issue("32"))
        self.assertNotIn(self.company.id, self.env["res.company"]._timbro_sendable_company_ids())
        with self.assertRaisesRegex(TimbroRefusal, "La clave es del negocio con RNC 101850043"):
            self.company._timbro_client()

        self._connect(FakeTimbro())
        self.assertEqual(self.company.timbro_setup_state, "ready")
        self.assertIn(self.company.id, self.env["res.company"]._timbro_sendable_company_ids())

    def test_refresh_clears_an_issuer_mismatch_when_timbro_reports_the_company_rnc(self):
        self._connect(FakeTimbro())
        mismatched = FakeTimbro(numbering=numbering_readiness(ready=("31", "32"), issuer_tax_id="101850043"))
        with patch.object(type(self.company), "_timbro_new_client", side_effect=mismatched.client):
            self.company._timbro_refresh_readiness()
        self.assertEqual(self.company.timbro_setup_state, "issuer_mismatch")

        matching = FakeTimbro()
        with patch.object(type(self.company), "_timbro_new_client", side_effect=matching.client):
            self.assertTrue(self.company._timbro_refresh_readiness())
        self.assertEqual(matching.keys, [BILLING_KEY])
        self.assertEqual(self.company.timbro_issuer_tax_id, ISSUER_TAX_ID)
        self.assertEqual(self.company.timbro_setup_state, "ready")
        self.assertFalse(self.company._timbro_sending_blocker())

    def test_an_unknown_issuer_tax_id_is_confirmed_by_the_next_refresh(self):
        self._connect(FakeTimbro())
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({"timbro_issuer_tax_id": False})
        self.assertEqual(self.company.timbro_setup_state, "issuer_mismatch")
        self.assertEqual(self.company.timbro_setup_heading, "Revisa tu clave de facturación")
        self.assertEqual(
            self.company.timbro_setup_help,
            "Odoo todavía no sabe de qué negocio es la clave. Pulsa «Revisar ahora» para confirmarlo con Timbro.",
        )
        self.assertNotIn("False", self.company._timbro_sending_blocker())

        fake = FakeTimbro()
        with patch.object(type(self.company), "_timbro_new_client", side_effect=fake.client):
            self.env["res.company"]._cron_timbro_refresh_readiness()
        self.assertEqual(fake.keys, [BILLING_KEY])
        self.assertEqual(self.company.timbro_setup_state, "ready")

    def test_changing_the_company_rnc_stops_sending(self):
        self._connect(FakeTimbro())
        self.company.vat = "101850043"
        self.assertEqual(self.company.timbro_setup_state, "issuer_mismatch")
        self.assertEqual(
            self.company._timbro_sending_blocker(),
            "La clave es del negocio con RNC 131793916 y tu compañía tiene el RNC 101850043. "
            "Corrige el RNC o pega una clave del negocio con RNC 101850043.",
        )
        self.company.vat = "131793916"
        self.assertEqual(self.company.timbro_setup_state, "ready")
        self.assertFalse(self.company._timbro_sending_blocker())

    def test_other_refusals_are_explained_in_spanish(self):
        fake = FakeTimbro(error=testing.api_error(429, "rate_limited", request_id="req-429", message="Slow down"))
        self.assertEqual(
            self._refused(fake),
            "Timbro no pudo revisar tu clave de facturación (rate_limited). Inténtalo otra vez en unos minutos; "
            "si se repite, escríbenos. Referencia para soporte: req-429.",
        )
        fake = FakeTimbro(
            error=testing.api_error(409, "source_connection_conflict", request_id="req-409", message="Boom")
        )
        self.assertEqual(
            self._refused(fake),
            "Timbro no pudo revisar tu clave de facturación (source_connection_conflict). Inténtalo otra vez en "
            "unos minutos; si se repite, escríbenos. Referencia para soporte: req-409.",
        )

    def test_saving_settings_does_not_keep_a_pasted_key(self):
        settings = self._settings()
        settings.execute()
        self.env.flush_all()
        self.env.cr.execute("SELECT timbro_billing_key FROM res_config_settings WHERE id = %s", (settings.id,))
        self.assertIsNone(self.env.cr.fetchone()[0])

    def test_connect_asks_for_a_missing_rnc(self):
        self.company.vat = False
        self.assertEqual(self.company.timbro_setup_state, "rnc_missing")
        self.assertEqual(self.company.timbro_setup_heading, "¿Cuál es el RNC de tu negocio?")
        self.assertIn("Escribe el RNC de tu negocio", self._refused(FakeTimbro()))

    def test_non_dominican_company_is_unsupported(self):
        self.company.currency_id = self.env.ref("base.USD")
        self.assertEqual(self.company.timbro_setup_state, "unsupported")
        self.assertIn("República Dominicana", self._refused(FakeTimbro()))

    def test_copied_database_stops_calling_timbro(self):
        self._connect(FakeTimbro())
        with patch.object(type(self.company), "_timbro_current_database_uuid", return_value="copia"):
            self.assertEqual(self.company.timbro_setup_state, "database_copy")
            self.assertEqual(self.company.timbro_setup_heading, "Esta base de datos es una copia")
            with self.assertRaisesRegex(TimbroRefusal, "Esta base de datos es una copia"):
                self.company._timbro_client()
            fake = FakeTimbro()
            self._connect(fake)
            self.assertEqual(self.company.timbro_database_uuid, "copia")
        self.assertEqual(fake.keys, [BILLING_KEY])

    def test_disconnect_deletes_the_key_and_identity(self):
        settings = self._connect(FakeTimbro())
        settings.action_timbro_disconnect()
        self.assertFalse(self._stored_key())
        self.assertEqual(self.company.timbro_connection_state, "not_connected")
        self.assertFalse(self.company.timbro_source_connection_id)
        self.assertFalse(self.company.timbro_environment)
        self.assertFalse(self.company.timbro_database_uuid)
        self.assertFalse(self.company.timbro_numbering_readiness_ids)
        self.assertEqual(self.company.timbro_setup_heading, "Pega tu clave de facturación")
        self.assertIn("https://app.timbro.do", self.company.timbro_setup_help)

    def test_rejected_key_on_refresh_asks_for_a_new_key(self):
        self._connect(FakeTimbro())
        fake = FakeTimbro(error=testing.api_error(401, "api_key_invalid"))
        with patch.object(type(self.company), "_timbro_new_client", side_effect=fake.client):
            self.assertFalse(self.company._timbro_refresh_readiness())
        self.assertEqual(self.company.timbro_setup_state, "key_rejected")
        self.assertEqual(self.company.timbro_setup_heading, "Timbro no acepta tu clave de facturación")

    def test_a_missing_grant_on_refresh_keeps_the_key(self):
        self._connect(FakeTimbro())
        fake = FakeTimbro(error=testing.api_error(403, "capability_missing"))
        with patch.object(type(self.company), "_timbro_new_client", side_effect=fake.client):
            self.assertFalse(self.company._timbro_refresh_readiness())
        self.assertEqual(self.company.timbro_connection_state, "connected")

    def test_neutralization_deletes_the_key(self):
        self._connect(FakeTimbro())
        self.env.flush_all()
        self.env.cr.execute(NEUTRALIZE_SQL.read_text(encoding="utf-8"))
        self.env.invalidate_all()
        self.assertFalse(self._stored_key())
        self.assertEqual(self.company.timbro_connection_state, "not_connected")
        self.assertFalse(self.company.timbro_database_uuid)

    def test_service_origin_is_overridden_only_by_the_server_configuration(self):
        self.assertEqual(self.company._timbro_new_client(BILLING_KEY).origin, "https://stamp.timbro.do")
        with patch.dict(config.options, {"l10n_do_timbro_origin": "https://stamp.example"}):
            self.assertEqual(self.company._timbro_new_client(BILLING_KEY).origin, "https://stamp.example")

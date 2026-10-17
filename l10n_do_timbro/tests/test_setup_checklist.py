from unittest.mock import patch

import httpx
from lxml import html
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from ..models.setup_progress import setup_progress
from .common import business, connect_signed_in, dominican_company, fake_timbro, sign_in

CERTIFICATE_MISSING = {
    "code": "signing_certificate_required",
    "owner": "merchant",
    "blocks": ["invoices"],
    "mode": "live",
    "documentTypes": ["E31", "E32"],
    "errors": [{"code": "signing_certificate_missing", "message": "No live signing certificate is on file."}],
}
SEQUENCE_REQUIRED = {
    "code": "sequence_required",
    "owner": "merchant",
    "blocks": ["invoices"],
    "mode": "live",
    "documentTypes": ["E31", "E32"],
    "errors": [{"code": "sequence_missing", "message": "No sequence is recorded for this document type."}],
}
PORTAL = "https://app.timbro.do"


def activate_spanish(env):
    env["res.lang"]._activate_lang("es_ES")
    env["ir.module.module"].search([("name", "=", "l10n_do_timbro")])._update_translations(filter_lang="es_ES")


def checklist(company):
    return html.fromstring(f"<div>{company._timbro_integration().invoices_setup_checklist}</div>")


def item(company, mode, code):
    return checklist(company).xpath(f"//div[@data-mode='{mode}']//li[@data-code='{code}']")


def link(element):
    return element[0].xpath(".//a/@href")


@tagged("post_install", "-at_install")
class TimbroSetupChecklistTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        activate_spanish(cls.env)
        cls.env, cls.company, _journal, _tax = dominican_company(cls.env)

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))

    def _connect(self, **values):
        self.timbro.business = business(**values)
        connect_signed_in(self.company)

    def test_a_business_without_its_certificate_is_told_to_upload_it_in_test_and_in_live(self):
        self._connect(
            invoices="pending",
            requirements=[
                {"code": "signing_certificate_required", "owner": "merchant", "blocks": ["invoices"], "mode": "test"},
                CERTIFICATE_MISSING,
            ],
            live={"E31": ["signing_certificate_missing"], "E32": ["signing_certificate_missing"]},
        )

        for mode in ("test", "live"):
            [entry] = item(self.company, mode, "signing_certificate_required")
            self.assertIn("Upload your digital certificate", entry.text_content())
            self.assertEqual(link([entry]), [f"{PORTAL}/onboarding"])
        self.assertIn("Affects: E31, E32", item(self.company, "live", "signing_certificate_required")[0].text_content())
        self.assertFalse(item(self.company, "test", "sequence_required"))
        self.assertEqual(self.company.timbro_invoicing_state, "action_required")

        spanish = item(self.company.with_context(lang="es_ES"), "live", "signing_certificate_required")[0]
        self.assertIn("Sube tu certificado digital", spanish.text_content())
        self.assertIn("Afecta a: E31, E32", spanish.text_content())
        self.assertIn("Abrir en Timbro", spanish.text_content())

    def test_a_business_without_sequences_is_sent_to_record_them_while_test_is_ready(self):
        self._connect(
            requirements=[SEQUENCE_REQUIRED],
            live={"E31": ["sequence_missing"], "E32": ["sequence_missing"]},
        )

        page = checklist(self.company)
        self.assertIn("Ready to issue e-CF.", page.xpath("//div[@data-mode='test']")[0].text_content())
        self.assertFalse(page.xpath("//div[@data-mode='test']//li"))
        [entry] = item(self.company, "live", "sequence_required")
        self.assertIn("Record your e-NCF sequences", entry.text_content())
        self.assertIn("No sequence is recorded for these types.", entry.text_content())
        self.assertEqual(link([entry]), [f"{PORTAL}/invoices/sequences"])
        self.assertEqual(self.company.timbro_invoicing_state, "ready")

        spanish = item(self.company.with_context(lang="es_ES"), "live", "sequence_required")[0]
        self.assertIn("Registra tus secuencias de e-NCF", spanish.text_content())
        self.assertIn("No hay ninguna secuencia registrada para estos tipos.", spanish.text_content())

    def test_the_checklist_empties_when_everything_is_ready_and_follows_the_business(self):
        self._connect(requirements=[SEQUENCE_REQUIRED], live={"E32": ["sequence_missing"]})
        self.assertTrue(item(self.company, "live", "sequence_required"))

        self.timbro.business = business(live={})
        self.company.action_timbro_refresh_readiness()

        self.assertFalse(checklist(self.company).xpath("//li"))
        self.assertEqual(len(checklist(self.company).xpath("//*[contains(text(), 'Ready to issue e-CF.')]")), 2)

        self.timbro.business = business(requirements=[SEQUENCE_REQUIRED], live={"E32": ["range_exhausted"]})
        self.env["timbro.integration"]._cron_refresh_readiness()
        self.assertTrue(item(self.company, "live", "sequence_required"))

    def test_an_unconnected_live_business_promises_no_dgii_step(self):
        waiting = {
            "code": "fiscal_binding_pending",
            "owner": "timbro",
            "blocks": ["invoices"],
            "mode": "live",
        }
        self._connect(requirements=[waiting])
        [entry] = item(self.company, "live", "fiscal_binding_pending")
        self.assertIn("Timbro is connecting your business with the DGII", entry.text_content())
        self.assertNotIn("authorization", entry.text_content())
        self.assertFalse(link([entry]))

    def test_every_item_is_written_in_spanish(self):
        progress = {
            mode: {
                "status": "inactive",
                "items": [
                    {"code": code, "owner": "merchant", "document_types": [], "reasons": [], "messages": []}
                    for code in (
                        "commercial_name_required",
                        "address_required",
                        "location_required",
                        "phone_required",
                        "default_income_type_required",
                        "contact_email_verification_required",
                        "fiscal_details_rejected",
                        "legal_issuer_profile_required",
                        "taxpayer_registration_required",
                        "signing_certificate_required",
                        "signing_certificate_expiring",
                        "sequence_required",
                        "sequence_confirmation_pending",
                        "test_fiscal_document_rejected",
                        "test_fiscal_document_pending",
                        "test_fiscal_document_send_pending",
                        "test_fiscal_document_operator_required",
                        "fiscal_binding_pending",
                        "legal_issuer_sync_pending",
                        "fiscal_setup_unavailable",
                        "fiscal_binding_conflict",
                        "fiscal_issuer_rejected",
                        "capabilities_required",
                        "setup_incomplete",
                        "a_code_from_a_newer_timbro",
                    )
                ],
            }
            for mode in ("test", "live")
        }
        self._connect()
        self.company._timbro_integration().write({"invoices_setup_progress": progress})
        english = checklist(self.company).xpath("//li")
        spanish = checklist(self.company.with_context(lang="es_ES")).xpath("//li")
        self.assertEqual(len(english), len(spanish))
        for before, after in zip(english, spanish, strict=True):
            code = before.get("data-code")
            self.assertNotEqual(
                before.xpath(".//*[@class='fw-bold']")[0].text,
                after.xpath(".//*[@class='fw-bold']")[0].text,
                f"{code} is not translated",
            )
            self.assertNotEqual(before.xpath(".//div")[0].text, after.xpath(".//div")[0].text, f"{code} hint")

    def test_a_certificate_that_is_not_missing_is_replaced_in_settings(self):
        self._connect(live={"E32": ["signing_certificate_expired"]})
        [entry] = item(self.company, "live", "signing_certificate_required")
        self.assertIn("Replace your digital certificate", entry.text_content())
        self.assertIn("The certificate has expired.", entry.text_content())
        self.assertEqual(link([entry]), [f"{PORTAL}/settings/business?tab=invoicing"])


@tagged("post_install", "-at_install")
class TimbroSetupProgressTests(TransactionCase):
    def test_only_what_stops_invoicing_is_listed_for_each_mode(self):
        progress = setup_progress(
            {
                "capabilities": {"invoices": {"test": {"status": "active"}, "live": {"status": "inactive"}}},
                "requirements": [
                    {"code": "payments_profile_required", "owner": "merchant", "blocks": ["payments"]},
                    {"code": "address_required", "owner": "merchant", "blocks": []},
                    {"code": "signing_certificate_expiring", "owner": "merchant", "blocks": []},
                    {"code": "sequence_required", "owner": "merchant", "blocks": ["invoices"], "mode": "live"},
                ],
            },
            "test",
        )

        self.assertEqual(progress["test"]["status"], "active")
        self.assertEqual([entry["code"] for entry in progress["test"]["items"]], ["signing_certificate_expiring"])
        self.assertEqual([entry["code"] for entry in progress["live"]["items"]], ["sequence_required"])

    def test_a_type_reason_adds_what_no_requirement_names(self):
        business_with_reasons = {
            "capabilities": {"invoices": {"test": {"status": "inactive"}, "live": {"status": "inactive"}}},
            "requirements": [
                {"code": "signing_certificate_expiring", "owner": "merchant", "blocks": [], "mode": "live"},
            ],
            "invoicing": {
                "test": {
                    "documentTypes": [
                        {"type": "E31", "status": "actionRequired", "reasons": ["sequence_missing"]},
                    ]
                },
                "live": {
                    "documentTypes": [
                        {"type": "E31", "status": "actionRequired", "reasons": ["signing_certificate_expired"]},
                        {"type": "E32", "status": "actionRequired", "reasons": ["signing_certificate_expired"]},
                        {"type": "E34", "status": "ready"},
                    ]
                },
            },
        }

        progress = setup_progress(business_with_reasons, "test")

        # Test sequences are automatic, so a reason about them asks nothing of the merchant.
        self.assertEqual([entry["code"] for entry in progress["test"]["items"]], ["setup_incomplete"])
        [expired] = progress["live"]["items"]
        self.assertEqual(expired["code"], "signing_certificate_required")
        self.assertEqual(expired["document_types"], ["E31", "E32"])
        self.assertEqual(expired["reasons"], ["signing_certificate_expired"])

    def test_sequence_reason_names_match_the_invoice_business_contract(self):
        sequence_reasons = (
            "sequence_missing",
            "range_exhausted",
            "sequence_expired",
            "sequence_expiration_invalid",
            "sequence_range_overlap",
            "sequence_rejected_by_dgii",
        )
        pending_reasons = ("sequence_not_active", "sequence_not_observed")
        reason_entries = [
            {"type": f"E{index + 31}", "status": "actionRequired", "reasons": [reason]}
            for index, reason in enumerate((*sequence_reasons, *pending_reasons))
        ]
        progress = setup_progress(
            {
                "capabilities": {"invoices": {"live": {"status": "inactive"}}},
                "invoicing": {"live": {"documentTypes": reason_entries}},
            },
            "live",
        )

        items = {entry["code"]: entry for entry in progress["live"]["items"]}
        self.assertEqual(items["sequence_required"]["reasons"], list(sequence_reasons))
        self.assertEqual(items["sequence_confirmation_pending"]["reasons"], list(pending_reasons))


@tagged("post_install", "-at_install")
class TimbroTestInvoiceTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        activate_spanish(cls.env)
        cls.env, cls.company, _journal, _tax = dominican_company(cls.env)

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        connect_signed_in(self.company)

    def test_the_test_invoice_is_one_e32_and_its_result_is_shown(self):
        notification = self.company._timbro_integration().action_send_test_invoice()

        [request] = self.timbro.created
        self.assertEqual(request["type"], "E32")
        self.assertEqual(request["invoiceReference"], request["source"]["id"])
        self.assertEqual(notification["params"]["type"], "success")
        self.assertIn("Accepted by the DGII. E320000000001", notification["params"]["message"])
        self.assertEqual(self.company._timbro_integration().invoices_test_invoice["status"], "accepted")
        summary = checklist(self.company).xpath("//div[@data-status='accepted']")[0].text_content()
        self.assertIn("Accepted by the DGII.", summary)
        self.assertIn("E320000000001", summary)

        spanish = checklist(self.company.with_context(lang="es_ES")).xpath("//div[@data-status='accepted']")
        self.assertIn("Aceptada por la DGII.", spanish[0].text_content())

    def test_an_invoice_the_dgii_has_not_answered_is_looked_at_again_instead_of_sent_twice(self):
        self.timbro.invoice_overrides = {"status": "processing"}
        notification = self.company._timbro_integration().action_send_test_invoice()
        self.assertEqual(notification["params"]["type"], "info")
        self.assertEqual(self.company._timbro_integration().invoices_test_invoice["status"], "processing")

        self.company._timbro_integration().action_send_test_invoice()
        self.assertEqual(len(self.timbro.created), 1)

        invoice_id = self.company._timbro_integration().invoices_test_invoice["id"]
        self.timbro.invoices[invoice_id]["status"] = "accepted"
        self.company._timbro_refresh_readiness()
        self.assertEqual(self.company._timbro_integration().invoices_test_invoice["status"], "accepted")

        self.company._timbro_integration().action_send_test_invoice()
        self.assertEqual(len(self.timbro.created), 2)

    def test_a_rejected_test_invoice_shows_the_reason(self):
        self.timbro.invoice_overrides = {
            "status": "rejected",
            "fiscalIdentity": None,
            "diagnostics": [{"code": "invalid_total", "message": "El monto no coincide."}],
        }
        notification = self.company._timbro_integration().action_send_test_invoice()

        self.assertEqual(notification["params"]["type"], "warning")
        self.assertTrue(notification["params"]["sticky"])
        self.assertEqual(self.company._timbro_integration().invoices_test_invoice["status"], "rejected")
        self.assertEqual(self.company._timbro_integration().invoices_test_invoice["detail"], "El monto no coincide.")
        self.assertIn("El monto no coincide.", checklist(self.company).text_content())

    def test_a_refusal_from_timbro_reaches_the_administrator_in_words(self):
        self.timbro.refusal = httpx.Response(
            403, json={"code": "permission_denied", "title": "Forbidden", "problems": []}
        )
        with self.assertRaisesRegex(UserError, "does not have permission"):
            self.company._timbro_integration().action_send_test_invoice()
        self.assertFalse(self.company._timbro_integration().invoices_test_invoice)

    def test_live_mode_never_sends_a_test_invoice(self):
        self.company._timbro_integration().write({"mode": "live"})
        with self.assertRaisesRegex(UserError, "Only test mode sends a test e-CF"):
            self.company._timbro_integration().action_send_test_invoice()
        self.assertEqual(self.timbro.created, [])


@tagged("post_install", "-at_install")
class TimbroSequenceRecordTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env, cls.company, _journal, _tax = dominican_company(cls.env)

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())

    def can_record(self):
        return self.env["res.config.settings"].create({}).timbro_can_record_sequences

    def test_an_integration_approved_for_live_mode_records_a_sequence_from_odoo(self):
        sign_in(self.company, self.timbro)
        self.assertFalse(self.can_record(), "sequences are recorded only in live mode")
        self.timbro.grant_live()
        self.company._timbro_switch_to_live()
        self.assertTrue(self.can_record())

        self.timbro.business = business(live={})
        self.env["l10n_do_timbro.sequence.record"].create(
            {"document_type": "E32", "first_number": 1, "last_number": 500, "expires_on": "2027-12-31"}
        ).action_record()

        self.assertEqual(
            self.timbro.recorded_sequences,
            [{"documentType": "E32", "firstNumber": 1, "lastNumber": 500, "expiresOn": "2027-12-31"}],
        )
        self.assertEqual(self.company._timbro_integration().invoices_setup_progress["live"]["status"], "active")

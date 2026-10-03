from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from .. import _post_init_hook
from .common import BILLING_KEY


@tagged("post_install", "-at_install")
class TimbroInstallPresetsTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env["res.company"].create(
            {
                "name": "Colmado Timbro",
                "country_id": cls.env.ref("base.do").id,
            }
        )
        cls.env.user.company_ids |= cls.company
        cls.env["account.chart.template"].try_loading("do", cls.company, install_demo=False)

    def _tax(self, xmlid):
        return self.env["account.chart.template"].with_company(self.company).ref(xmlid)

    def _journals(self):
        return self.env["account.journal"].search(
            [
                ("company_id", "=", self.company.id),
                ("type", "in", ("sale", "purchase")),
            ]
        )

    def test_dominican_company_uses_fiscal_documents_on_sale_and_purchase_journals(self):
        self.assertTrue(self.company._localization_use_documents())
        journals = self._journals()
        self.assertEqual(set(journals.mapped("type")), {"sale", "purchase"})
        self.assertTrue(all(journals.mapped("l10n_latam_use_documents")))

    def test_chart_taxes_receive_dgii_treatments_and_uncertain_taxes_stay_unmapped(self):
        self.assertEqual(self._tax("tax_18_sale").l10n_do_fiscal_tax_treatment, "itbis_18")
        self.assertEqual(self._tax("tax_18_purch").l10n_do_fiscal_tax_treatment, "itbis_18")
        self.assertEqual(self._tax("tax_16_sale").l10n_do_fiscal_tax_treatment, "itbis_16")
        self.assertEqual(self._tax("tax_16_purch").l10n_do_fiscal_tax_treatment, "itbis_16")
        self.assertEqual(self._tax("tax_0_sale").l10n_do_fiscal_tax_treatment, "exempt")
        self.assertEqual(self._tax("tax_0_purch").l10n_do_fiscal_tax_treatment, "exempt")
        self.assertEqual(self._tax("tax_0_sale_itbis").l10n_do_fiscal_tax_treatment, "zero_rated")
        tip = self._tax("tax_tip_sale")
        self.assertEqual(tip.l10n_do_fiscal_additional_tax, "legal_tip")
        self.assertFalse(tip.l10n_do_fiscal_tax_treatment)
        for xmlid in ("ret_5_income_gov", "ret_30_tax_moral_sale"):
            tax = self._tax(xmlid)
            self.assertFalse(tax.l10n_do_fiscal_tax_treatment, xmlid)
            self.assertEqual(tax.l10n_do_fiscal_additional_tax, "none", xmlid)
            self.assertFalse(tax.timbro_withholding, xmlid)
        self.assertEqual(self._tax("ret_100_tax_person").timbro_withholding, "itbis")
        self.assertEqual(self._tax("ret_15_income_person").timbro_withholding, "income_tax")
        self.assertEqual(self._tax("ret_27_income_remittance").timbro_withholding, "income_tax")
        self.assertFalse(self._tax("tax_group_person_services_15").timbro_withholding)

    def test_final_consumer_contact_and_default_income_type(self):
        partner = self.company.timbro_final_consumer_partner_id
        self.assertEqual(partner.name, "Consumidor final")
        self.assertEqual(partner.company_id, self.company)
        self.assertFalse(partner.vat)
        self.assertEqual(self.company.l10n_do_fiscal_default_income_type, "01")

    def test_provider_preset_preserves_country_classification_and_provider_metadata(self):
        withholding = self._tax("ret_100_tax_person")
        withholding.timbro_withholding = False
        withholding.l10n_do_fiscal_additional_tax = "legal_tip"

        self.company._timbro_preset_withholdings()

        self.assertEqual(withholding.l10n_do_fiscal_additional_tax, "legal_tip")
        self.assertFalse(withholding.timbro_withholding)
        self.assertEqual(self._tax("tax_18_sale").l10n_do_fiscal_tax_treatment, "itbis_18")

    def test_presets_are_idempotent_and_keep_merchant_values(self):
        consumer = self.company.timbro_final_consumer_partner_id
        self._tax("tax_18_sale").l10n_do_fiscal_tax_treatment = "exempt"
        _post_init_hook(self.env)
        _post_init_hook(self.env)

        self.assertEqual(self.company.timbro_final_consumer_partner_id, consumer)
        self.assertEqual(
            self.env["res.partner"].search_count(
                [
                    ("company_id", "=", self.company.id),
                    ("name", "=", "Consumidor final"),
                ]
            ),
            1,
        )
        self.assertEqual(self._tax("tax_18_sale").l10n_do_fiscal_tax_treatment, "exempt")

    def test_non_dominican_company_is_left_alone(self):
        other = self.env["res.company"].create({"name": "Otra empresa", "country_id": self.env.ref("base.us").id})
        other._timbro_apply_presets()
        self.assertFalse(other.timbro_final_consumer_partner_id)
        self.assertFalse(other._localization_use_documents())

    def test_required_stack_has_one_country_catalog(self):
        prefixes = ["B01", "B02", "E31", "E32", "E33", "E34", "E41", "E43", "E44", "E45", "E46", "E47"]
        document_types = self.env["l10n_latam.document.type"].search(
            [("country_id", "=", self.env.ref("base.do").id), ("doc_code_prefix", "in", prefixes)]
        )
        actual_prefixes = document_types.mapped("doc_code_prefix")
        self.assertEqual(set(actual_prefixes), set(prefixes))
        self.assertEqual(len(actual_prefixes), len(set(actual_prefixes)))

    def test_customer_invoice_defaults_to_e32_and_offers_e31_for_an_rnc(self):
        DocumentType = self.env["l10n_latam.document.type"]
        journal = self._journals().filtered(lambda record: record.type == "sale")[:1]
        consumer = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "out_invoice",
                    "journal_id": journal.id,
                    "partner_id": self.company.timbro_final_consumer_partner_id.id,
                }
            )
        )
        self.assertEqual(consumer.l10n_latam_document_type_id, DocumentType._timbro_for_code("32"))
        self.assertIn(self.env.ref("l10n_do_fiscal.b02_ncf"), consumer.l10n_latam_available_document_type_ids)
        self.assertNotIn(self.env.ref("l10n_do_fiscal.b01_ncf"), consumer.l10n_latam_available_document_type_ids)
        self.assertEqual(
            consumer.l10n_latam_available_document_type_ids.filtered(
                lambda document_type: document_type.doc_code_prefix.startswith("E")
            ),
            DocumentType._timbro_for_code("32"),
        )

        customer = self.env["res.partner"].create(
            {"name": "Cliente con RNC", "vat": "101850043", "country_id": self.env.ref("base.do").id}
        )
        credit = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "out_invoice",
                    "journal_id": journal.id,
                    "partner_id": customer.id,
                }
            )
        )
        self.assertEqual(credit.l10n_latam_document_type_id, DocumentType._timbro_for_code("31"))
        self.assertIn(self.env.ref("l10n_do_fiscal.b01_ncf"), credit.l10n_latam_available_document_type_ids)
        self.assertIn(self.env.ref("l10n_do_fiscal.b02_ncf"), credit.l10n_latam_available_document_type_ids)
        self.assertEqual(
            set(
                credit.l10n_latam_available_document_type_ids.filtered(
                    lambda document_type: document_type.doc_code_prefix.startswith("E")
                ).mapped("code")
            ),
            {"31", "32", "45"},
        )

        foreign = self.env["res.partner"].create(
            {
                "name": "Buyer abroad",
                "vat": "PASSPORT-9",
                "timbro_fiscal_identity_kind": "foreign",
                "timbro_e44_buyer_kind": "foreign_diplomat",
            }
        )
        export = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "out_invoice",
                    "journal_id": journal.id,
                    "partner_id": foreign.id,
                }
            )
        )
        self.assertEqual(export.l10n_latam_document_type_id, DocumentType._timbro_for_code("32"))
        self.assertEqual(
            set(
                export.l10n_latam_available_document_type_ids.filtered(
                    lambda document_type: document_type.doc_code_prefix.startswith("E")
                ).mapped("code")
            ),
            {"32", "44", "46"},
        )

    def test_unowned_e_type_is_refused_before_any_issuance_operation(self):
        journal = self._journals().filtered(lambda record: record.type == "sale")[:1]
        customer = self.env["res.partner"].create(
            {"name": "Cliente de prueba", "vat": "101850043", "country_id": self.env.ref("base.do").id}
        )
        invoice = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "move_type": "out_invoice",
                    "company_id": self.company.id,
                    "journal_id": journal.id,
                    "partner_id": customer.id,
                    "invoice_date": "2026-09-01",
                    "invoice_line_ids": [
                        (
                            0,
                            0,
                            {
                                "name": "Servicio de prueba",
                                "quantity": 1,
                                "price_unit": 100,
                                "account_id": self.company.income_account_id.id,
                            },
                        )
                    ],
                }
            )
        )
        unsupported = self.env["l10n_latam.document.type"].create(
            {
                "name": "Tipo electrónico sin emisor",
                "code": "99",
                "doc_code_prefix": "E99",
                "country_id": self.env.ref("base.do").id,
                "internal_type": "invoice",
            }
        )
        self.assertNotIn(unsupported, invoice.l10n_latam_available_document_type_ids)
        invoice.l10n_latam_document_type_id = unsupported
        with self.assertRaisesRegex(UserError, "has no issuer"):
            invoice.action_post()
        self.assertEqual(invoice.state, "draft")
        self.assertFalse(invoice.l10n_do_fiscal_ncf_number_ids)
        self.assertFalse(invoice.timbro_source_id)
        self.assertFalse(self.env["l10n_do_timbro.outbox"].search_count([("move_id", "=", invoice.id)]))

    def test_connecting_is_refused_while_another_einvoice_module_is_installed(self):
        self.env["ir.module.module"].create(
            {
                "name": "l10n_do_ecf_invoicing",
                "shortdesc": "Facturación electrónica DO",
                "state": "installed",
            }
        )
        self.company.invalidate_recordset(["timbro_conflict_message"])
        message = (
            "Hay otro módulo de facturación electrónica instalado (Facturación electrónica DO); "
            "desinstálalo antes de conectar Timbro para no enviar cada factura dos veces."
        )
        self.assertEqual(self.company.timbro_conflict_message, message)
        self.assertEqual(self.company.timbro_setup_state, "conflict")
        with self.assertRaises(UserError) as caught:
            self.company._timbro_connect(BILLING_KEY)
        self.assertEqual(str(caught.exception), message)

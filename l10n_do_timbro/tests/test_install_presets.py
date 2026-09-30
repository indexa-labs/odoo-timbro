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
        self.assertEqual(self._tax("tax_18_sale").timbro_tax_treatment, "itbis_18")
        self.assertEqual(self._tax("tax_18_purch").timbro_tax_treatment, "itbis_18")
        self.assertEqual(self._tax("tax_16_sale").timbro_tax_treatment, "itbis_16")
        self.assertEqual(self._tax("tax_16_purch").timbro_tax_treatment, "itbis_16")
        self.assertEqual(self._tax("tax_0_sale").timbro_tax_treatment, "exempt")
        self.assertEqual(self._tax("tax_0_purch").timbro_tax_treatment, "exempt")
        self.assertEqual(self._tax("tax_0_sale_itbis").timbro_tax_treatment, "zero_rated")
        tip = self._tax("tax_tip_sale")
        self.assertEqual(tip.timbro_additional_tax, "legal_tip")
        self.assertFalse(tip.timbro_tax_treatment)
        for xmlid in ("ret_5_income_gov", "ret_30_tax_moral_sale"):
            tax = self._tax(xmlid)
            self.assertFalse(tax.timbro_tax_treatment, xmlid)
            self.assertEqual(tax.timbro_additional_tax, "none", xmlid)
            self.assertFalse(tax.timbro_withholding, xmlid)
        self.assertEqual(self._tax("ret_100_tax_person").timbro_withholding, "itbis")
        self.assertEqual(self._tax("ret_10_income_person").timbro_withholding, "income_tax")
        self.assertEqual(self._tax("ret_27_income_remittance").timbro_withholding, "income_tax")
        self.assertFalse(self._tax("tax_group_person_services").timbro_withholding)

    def test_final_consumer_contact_and_default_income_type(self):
        partner = self.company.timbro_final_consumer_partner_id
        self.assertEqual(partner.name, "Consumidor final")
        self.assertEqual(partner.company_id, self.company)
        self.assertFalse(partner.vat)
        self.assertEqual(self.company.timbro_default_income_type, "01")

    def test_presets_are_idempotent_and_keep_merchant_values(self):
        consumer = self.company.timbro_final_consumer_partner_id
        self._tax("tax_18_sale").timbro_tax_treatment = "exempt"
        in_use = (
            self._journals()
            .filtered(lambda journal: journal.type == "sale")[:1]
            .copy(
                {
                    "name": "Ventas en uso",
                    "code": "VUSO",
                    "l10n_latam_use_documents": False,
                }
            )
        )
        move = self.env["account.move"].create(
            {
                "move_type": "entry",
                "journal_id": in_use.id,
                "line_ids": [
                    (0, 0, {"account_id": self.company.income_account_id.id, "credit": 10}),
                    (0, 0, {"account_id": self.company.account_default_pos_receivable_account_id.id, "debit": 10}),
                ],
            }
        )
        move.action_post()
        fresh = in_use.copy({"name": "Ventas nuevas", "code": "VNUE", "l10n_latam_use_documents": False})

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
        self.assertEqual(self._tax("tax_18_sale").timbro_tax_treatment, "exempt")
        self.assertFalse(in_use.l10n_latam_use_documents)
        self.assertTrue(fresh.l10n_latam_use_documents)

    def test_non_dominican_company_is_left_alone(self):
        other = self.env["res.company"].create({"name": "Otra empresa", "country_id": self.env.ref("base.us").id})
        other._timbro_apply_presets()
        self.assertFalse(other.timbro_final_consumer_partner_id)
        self.assertFalse(other._localization_use_documents())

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

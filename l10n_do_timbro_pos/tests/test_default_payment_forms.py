# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo.addons.l10n_do_timbro.tests.common import dominican_company
from odoo.addons.l10n_do_timbro_pos.models.pos_payment_method import DGII_PAYMENT_FORM_BY_JOURNAL_FORM
from odoo.addons.point_of_sale.tests.common import CommonPosTest
from odoo.tests import Form, tagged


@tagged("post_install", "-at_install")
class DominicanPosPaymentFormTests(CommonPosTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env, cls.company, _sale_journal, _tax = dominican_company(
            cls.env, name="POS Payment Form Company", vat="131793916"
        )
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)
        cls.transfer_journal = cls.chart.ref("bank")
        cls.card_journal = cls.env["account.journal"].search(
            [("company_id", "=", cls.company.id), ("type", "=", "bank"), ("l10n_do_payment_form", "=", "card")],
            limit=1,
        )

    def test_bank_pos_method_uses_its_journal_payment_form_as_its_default(self):
        methods = self.env["pos.payment.method"].create(
            [
                {
                    "name": "POS Transfer",
                    "company_id": self.company.id,
                    "type": "bank",
                    "journal_id": self.transfer_journal.id,
                },
                {
                    "name": "POS Card",
                    "company_id": self.company.id,
                    "type": "bank",
                    "journal_id": self.card_journal.id,
                },
            ]
        )

        self.assertEqual(methods.mapped("l10n_do_payment_form"), ["2", "3"])

    def test_bank_pos_method_maps_all_dominican_journal_payment_forms(self):
        self.assertEqual(
            DGII_PAYMENT_FORM_BY_JOURNAL_FORM,
            {"cash": "1", "bank": "2", "card": "3", "gift": "5", "swap": "6", "other": "8"},
        )
        available_forms = {
            code for code, _label in self.env["account.journal"]._fields["l10n_do_payment_form"].selection
        }
        expected = [
            (form_code, dgii_code)
            for form_code, dgii_code in (("gift", "5"), ("swap", "6"), ("other", "8"))
            if form_code in available_forms
        ]
        self.assertTrue(expected)
        for index, (form_code, dgii_code) in enumerate(expected, start=1):
            journal = self.env["account.journal"].create(
                {
                    "name": f"POS Journal {form_code}",
                    "type": "bank",
                    "code": f"PF{index}",
                    "company_id": self.company.id,
                    "l10n_do_payment_form": form_code,
                }
            )
            method = self.env["pos.payment.method"].create(
                {
                    "name": f"POS {form_code}",
                    "company_id": self.company.id,
                    "type": "bank",
                    "journal_id": journal.id,
                }
            )
            self.assertEqual(method.l10n_do_payment_form, dgii_code, form_code)

    def test_an_existing_explicit_payment_form_survives_journal_default_changes(self):
        method = self.env["pos.payment.method"].create(
            {
                "name": "POS Other",
                "company_id": self.company.id,
                "type": "bank",
                "journal_id": self.transfer_journal.id,
                "l10n_do_payment_form": "8",
            }
        )

        self.transfer_journal.l10n_do_payment_form = "card"

        self.assertEqual(method.l10n_do_payment_form, "8")

    def test_selecting_a_transfer_journal_in_the_native_form_defaults_to_transfer(self):
        with Form(self.env["pos.payment.method"].with_company(self.company)) as form:
            form.name = "Transfer"
            form.type = "bank"
            form.journal_id = self.transfer_journal
            form.outstanding_account_id = self.chart.ref("account_journal_payment_debit_account_id")
            self.assertEqual(form.l10n_do_payment_form, "2")

    def test_new_dominican_register_derives_forms_from_its_default_journals(self):
        sale_journal = self.chart.ref("sale")
        config = (
            self.env["pos.config"]
            .with_company(self.company)
            .create(
                {
                    "name": "New Dominican payment-form register",
                    "company_id": self.company.id,
                    "journal_id": sale_journal.id,
                    "l10n_do_pos_fiscal_family": False,
                }
            )
        )

        bank_methods = config.payment_method_ids.filtered(lambda method: method.type == "bank")
        self.assertEqual(
            {method.journal_id.l10n_do_payment_form: method.l10n_do_payment_form for method in bank_methods},
            {"bank": "2", "card": "3"},
        )

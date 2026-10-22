# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo.addons.point_of_sale.tests.common import CommonPosTest
from odoo.tests import Form, tagged


@tagged("post_install", "-at_install")
class PosTimbroDefaultJournalTests(CommonPosTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.DOP").active = True
        company = cls.env["res.company"].create(
            {
                "name": "POS Checkout Journal Company",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        cls.env.user.company_ids |= company
        cls.env["account.chart.template"].try_loading("do", company, install_demo=False)
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[*cls.env.companies.ids, company.id]))
        cls.company = company.with_env(cls.env)
        cls.chart = cls.env["account.chart.template"].with_company(cls.company)
        cls.transfer_journal = cls.chart.ref("bank")
        cls.provider = cls.env["payment.provider"].search(
            [
                ("company_id", "=", cls.company.id),
                ("code", "=", "timbro"),
            ]
        )
        cls.provider.ensure_one()
        cls.card_journal = cls.provider.journal_id
        cls.provider_line = cls.card_journal.inbound_payment_method_line_ids.filtered(
            lambda line: line.payment_provider_id == cls.provider
        )[:1]

    def test_new_timbro_method_defaults_to_provider_journal_and_keeps_explicit_journals(self):
        defaults = {
            "company_id": self.company.id,
            "type": "bank",
            "payment_method_type": "external_qr",
            "payment_provider": "timbro",
        }
        method = self.env["pos.payment.method"].create({"name": "Timbro Checkout", **defaults})
        explicit = self.env["pos.payment.method"].create(
            {
                "name": "Timbro Checkout Existing Journal",
                "journal_id": self.transfer_journal.id,
                **defaults,
            }
        )
        from_context = (
            self.env["pos.payment.method"]
            .with_context(
                default_company_id=self.company.id,
                default_payment_provider="timbro",
                default_journal_id=self.transfer_journal.id,
            )
            .create({"name": "Timbro Checkout Context Journal", "type": "bank", "payment_method_type": "external_qr"})
        )
        context_account = self.env["account.account"].search(
            [("company_ids", "in", self.company.id), ("id", "!=", self.provider_line.payment_account_id.id)],
            limit=1,
        )
        with_context_account = (
            self.env["pos.payment.method"]
            .with_context(
                default_company_id=self.company.id,
                default_payment_provider="timbro",
                default_outstanding_account_id=context_account.id,
            )
            .create({"name": "Timbro Checkout Context Account", "type": "bank", "payment_method_type": "external_qr"})
        )

        self.assertEqual(method.journal_id, self.card_journal)
        self.assertEqual(method.outstanding_account_id, self.provider_line.payment_account_id)
        self.assertEqual(explicit.journal_id, self.transfer_journal)
        self.assertEqual(from_context.journal_id, self.transfer_journal)
        self.assertEqual(with_context_account.outstanding_account_id, context_account)

    def test_selecting_timbro_in_the_native_form_fills_the_payment_accounts(self):
        custom_account = self.chart.ref("account_journal_payment_debit_account_id").copy(
            {"name": "Checkout outstanding receipts", "code": "11010999"}
        )
        self.provider_line.payment_account_id = custom_account
        with Form(self.env["pos.payment.method"].with_company(self.company)) as form:
            form.name = "Timbro Checkout"
            form.type = "bank"
            form.payment_method_type = "external_qr"
            form.payment_provider = "timbro"
            self.assertEqual(form.journal_id, self.card_journal)
            self.assertEqual(form.outstanding_account_id, self.provider_line.payment_account_id)
        self.assertEqual(form.record.outstanding_account_id, custom_account)

    def test_native_form_keeps_explicit_account_and_other_journal_defaults(self):
        native_account = self.chart.ref("account_journal_payment_debit_account_id")
        custom_account = native_account.copy({"name": "Checkout outstanding receipts", "code": "11010999"})
        self.provider_line.payment_account_id = custom_account
        other_journal = self.card_journal.copy({"name": "Another bank"})
        with Form(self.env["pos.payment.method"].with_company(self.company)) as form:
            form.name = "Timbro Checkout"
            form.type = "bank"
            form.payment_method_type = "external_qr"
            form.payment_provider = "timbro"
            form.journal_id = other_journal
            self.assertEqual(form.outstanding_account_id, native_account)
            form.journal_id = self.card_journal
            self.assertEqual(form.outstanding_account_id, custom_account)
            form.outstanding_account_id = native_account
        self.assertEqual(form.record.outstanding_account_id, native_account)

    def test_native_form_keeps_context_outstanding_account(self):
        context_account = self.chart.ref("account_journal_payment_debit_account_id").copy(
            {"name": "Explicit POS outstanding receipts", "code": "11010999"}
        )
        with Form(
            self.env["pos.payment.method"]
            .with_company(self.company)
            .with_context(default_outstanding_account_id=context_account.id)
        ) as form:
            form.name = "Timbro Checkout"
            form.type = "bank"
            form.payment_method_type = "external_qr"
            form.payment_provider = "timbro"
            self.assertEqual(form.journal_id, self.card_journal)
            self.assertEqual(form.outstanding_account_id, context_account)
        self.assertEqual(form.record.outstanding_account_id, context_account)

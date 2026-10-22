from odoo.addons.timbro.tests.common import timbro_company
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TimbroDefaultPaymentTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env, cls.company = timbro_company(cls.env)
        cls.env["account.chart.template"].try_loading("do", cls.company, install_demo=False)

    def _provider(self):
        return self.env["payment.provider"].search([("company_id", "=", self.company.id), ("code", "=", "timbro")])

    def test_new_provider_uses_card_journal_and_native_outstanding_account(self):
        provider = self._provider()
        journal = provider.journal_id
        self.assertEqual(journal.company_id, self.company)
        self.assertEqual(journal.type, "bank")
        self.assertEqual(journal.l10n_do_payment_form, "card")
        line = journal.inbound_payment_method_line_ids.filtered(lambda line: line.payment_provider_id == provider)
        self.assertEqual(len(line), 1)
        self.assertEqual(line.code, "timbro")
        self.assertEqual(
            line.payment_account_id, self.env["account.chart.template"].ref("account_journal_payment_debit_account_id")
        )

    def test_explicit_provider_mapping_is_preserved(self):
        provider = self._provider()
        bank = self.env["account.chart.template"].ref("bank")
        provider.journal_id = bank
        line = bank.inbound_payment_method_line_ids.filtered(lambda line: line.payment_provider_id == provider)
        line.payment_account_id = self.company.transfer_account_id
        provider.invalidate_recordset(["journal_id"])
        self.assertEqual(provider.journal_id, bank)
        provider._ensure_payment_method_line()
        self.assertEqual(line.payment_account_id, self.company.transfer_account_id)

    def test_company_context_does_not_change_the_providers_journal(self):
        provider = self._provider()
        other_env, other_company = timbro_company(self.env, name="Other business")
        other_env["account.chart.template"].try_loading("do", other_company, install_demo=False)
        provider = provider.with_company(other_company)
        provider.invalidate_recordset(["journal_id"])
        self.assertEqual(provider.journal_id.company_id, self.company)
        self.assertEqual(provider.journal_id.l10n_do_payment_form, "card")

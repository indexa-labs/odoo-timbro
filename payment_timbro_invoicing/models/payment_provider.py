from odoo import models


class PaymentProvider(models.Model):
    _inherit = "payment.provider"

    def _ensure_payment_method_line(self, allow_create=True):
        result = super()._ensure_payment_method_line(allow_create=allow_create)
        if self.code == "timbro" and self.company_id.chart_template == "do":
            lines = self.env["account.payment.method.line"].search(
                [
                    ("payment_provider_id", "=", self.id),
                    ("journal_id", "!=", False),
                    ("payment_account_id", "=", False),
                ]
            )
            for line in lines:
                if not self.env["account.payment"].search_count([("payment_method_line_id", "=", line.id)], limit=1):
                    # Core reuses the journal's unbound provider line without filling its outstanding account.
                    line.payment_account_id = self._get_payment_method_outstanding_account_id(line.payment_method_id)
        return result

    def _get_journal_domain(self):
        domain = super()._get_journal_domain()
        if self.code == "timbro" and self.company_id.chart_template == "do":
            domain += [
                ("l10n_do_payment_form", "=", "card"),
                ("currency_id", "in", (False, self.company_id.currency_id.id)),
            ]
        return domain

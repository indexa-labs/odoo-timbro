from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from .common import connect_timbro


@tagged("post_install", "-at_install")
class TimbroPostingReadinessTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        connect_timbro(cls.company, timbro_fiscal_readiness_state="ready")
        cls.readiness = (
            cls.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(l10n_do_timbro_readiness_internal=True)
        )
        cls.readiness.create(
            [
                {"company_id": cls.company.id, "document_type": "32", "status": "ready"},
                {
                    "company_id": cls.company.id,
                    "document_type": "31",
                    "status": "action_required",
                    "unavailable_reason": "authorization_missing",
                },
            ]
        )
        cls.dop = cls.env.ref("base.DOP")
        cls.dop.active = True
        cls.journal = cls.env["account.journal"].search(
            [("type", "=", "sale"), ("company_id", "=", cls.company.id)], limit=1
        )
        cls.income = cls.env["account.account"].search(
            [("account_type", "=", "income"), ("company_ids", "in", cls.company.ids)], limit=1
        )
        cls.tax = cls.env["account.tax"].create(
            {
                "name": "Timbro readiness ITBIS 18",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": cls.company.id,
                "l10n_do_fiscal_tax_treatment": "itbis_18",
            }
        )
        cls.rnc_partner = cls.env["res.partner"].create({"name": "Cliente con RNC", "vat": "101850043"})

    def _invoice(self, code, partner=None):
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "company_id": self.company.id,
                "currency_id": self.dop.id,
                "journal_id": self.journal.id,
                "partner_id": (partner or self.env["res.partner"].create({"name": "Consumidor"})).id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": "Café",
                            "account_id": self.income.id,
                            "quantity": 1,
                            "price_unit": 100,
                            "tax_ids": [(6, 0, self.tax.ids)],
                        },
                    )
                ],
                "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code(code).id,
            }
        )

    def _row(self, code):
        return self.company.sudo().timbro_numbering_readiness_ids.filtered(lambda row: row.document_type == code)

    def test_ready_type_posts_while_another_type_is_missing(self):
        move = self._invoice("32")
        with patch.object(type(self.company), "_timbro_refresh_readiness") as refresh:
            move.action_post()
        refresh.assert_not_called()
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.timbro_operation_status, "queued")

    def test_type_without_range_refreshes_once_then_refuses_by_name(self):
        moves = self._invoice("31", self.rnc_partner) | self._invoice("31", self.rnc_partner)
        with patch.object(type(self.company), "_timbro_refresh_readiness", return_value=True) as refresh:
            with self.assertRaises(UserError) as caught:
                moves.action_post()
        refresh.assert_called_once()
        self.assertEqual(
            str(caught.exception),
            "Todavía no puedes emitir Factura de Crédito Fiscal (E31): falta el rango de numeración de la DGII.",
        )

    def test_missing_row_is_refused_after_refresh(self):
        self._row("31").with_context(l10n_do_timbro_readiness_internal=True).unlink()
        move = self._invoice("31", self.rnc_partner)
        with patch.object(type(self.company), "_timbro_refresh_readiness", return_value=True) as refresh:
            with self.assertRaisesRegex(UserError, r"\(E31\): falta el rango de numeración de la DGII"):
                move.action_post()
        refresh.assert_called_once()

    def test_refresh_that_grants_the_range_lets_the_invoice_post(self):
        move = self._invoice("31", self.rnc_partner)
        row = self._row("31")

        def grant(company, **kwargs):
            row.with_context(l10n_do_timbro_readiness_internal=True).write(
                {
                    "status": "ready",
                    "unavailable_reason": False,
                }
            )
            return True

        with patch.object(type(self.company), "_timbro_refresh_readiness", autospec=True, side_effect=grant):
            move.action_post()
        self.assertEqual(move.state, "posted")

    def test_external_numbering_does_not_read_ranges(self):
        self.company.timbro_numbering_mode = "external"
        move = self._invoice("31", self.rnc_partner)
        move.write(
            {
                "timbro_external_fiscal_number": "E310000000001",
                "timbro_external_sequence_expires_on": "2030-12-31",
            }
        )
        with patch.object(type(self.company), "_timbro_refresh_readiness") as refresh:
            move.action_post()
        refresh.assert_not_called()
        self.assertEqual(move.state, "posted")

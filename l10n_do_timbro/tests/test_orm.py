"""Community Odoo 20 install/integration coverage."""

import base64
import json
from copy import deepcopy

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import BinaryBytes

from .common import connect_timbro

_PNG_PIXEL = BinaryBytes(
    base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=")
)


@tagged("post_install", "-at_install")
class OdooIntegrationTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("es_ES")
        cls.env["ir.module.module"].search(
            [
                ("name", "=", "l10n_do_timbro"),
            ]
        )._update_translations(filter_lang="es_ES")
        cls.company = cls.env.company
        cls.company.vat = "131793916"
        connect_timbro(cls.company)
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
                "name": "Timbro ITBIS 18",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "price_include": False,
                "company_id": cls.company.id,
                "l10n_do_fiscal_tax_treatment": "itbis_18",
            }
        )
        cls.account_user = (
            cls.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Timbro invoice user",
                    "login": "timbro-invoice-user",
                    "company_id": cls.company.id,
                    "company_ids": [Command.set(cls.company.ids)],
                    "group_ids": [
                        Command.set(
                            [
                                cls.env.ref("account.group_account_user").id,
                                cls.env.ref("account.group_account_manager").id,
                            ]
                        )
                    ],
                }
            )
        )

    def _invoice(self, document_type="32", move_type="out_invoice", partner=None, **extra):
        values = {
            "move_type": move_type,
            "company_id": self.company.id,
            "currency_id": self.dop.id,
            "journal_id": self.journal.id,
            "partner_id": (partner or self.env["res.partner"].create({"name": "Consumer E32"})).id,
            "invoice_line_ids": [
                (
                    0,
                    0,
                    {
                        "name": "Coffee",
                        "account_id": self.income.id,
                        "quantity": 1,
                        "price_unit": 100,
                        "discount": 10,
                        "tax_ids": [(6, 0, self.tax.ids)],
                    },
                )
            ],
            "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code(document_type).id,
        }
        values.update(extra)
        return self.env["account.move"].create(values)

    def test_user_messages_have_a_spanish_translation(self):
        company = self.company.with_context(lang="es_ES")
        heading, help_text = company._timbro_setup_copy("rnc_missing")
        self.assertEqual(heading, "¿Cuál es el RNC de tu negocio?")
        self.assertEqual(help_text, "Escríbelo como aparece en la DGII, sin guiones.")

    def test_a_mapping_error_reaches_a_spanish_user_in_spanish(self):
        untreated = self.tax.copy({"name": "Timbro tax without treatment", "l10n_do_fiscal_tax_treatment": False})
        move = self._invoice()
        move.invoice_line_ids.tax_ids = untreated
        with self.assertRaises(UserError) as caught:
            move.with_context(lang="es_ES").action_post()
        self.assertIn("no tiene tratamiento para la DGII", str(caught.exception))
        self.assertIn("inténtalo otra vez", str(caught.exception))

    def test_changed_admitted_invoice_never_creates_another_source_version(self):
        move = self._invoice()
        move.action_post()
        Outbox = self.env["l10n_do_timbro.outbox"]
        row = Outbox.search([("move_id", "=", move.id)])
        retained_payload = row.payload_json
        changed_request = deepcopy(json.loads(retained_payload))
        changed_request["items"][0]["unitPrice"] = "91.0000"
        for state in ("pending", "processing", "retry", "blocked", "succeeded"):
            with self.subTest(state=state):
                row.sudo().with_context(timbro_internal_outbox=True).write({"state": state})
                with self.assertRaisesRegex(UserError, "saved fiscal version"):
                    Outbox._create_from_move(move, changed_request)
                self.assertEqual(row.payload_json, retained_payload)
                self.assertEqual(row.source_version, "v1")
                self.assertEqual(Outbox.search_count([("move_id", "=", move.id)]), 1)

    def test_another_invoice_cannot_reuse_an_admitted_source(self):
        move = self._invoice()
        move.action_post()
        Outbox = self.env["l10n_do_timbro.outbox"]
        row = Outbox.search([("move_id", "=", move.id)])
        other_move = self._invoice()
        with self.assertRaisesRegex(UserError, "saved fiscal version"):
            Outbox._create_from_move(other_move, json.loads(row.payload_json))
        self.assertEqual(row.move_id, move)
        self.assertFalse(Outbox.search([("move_id", "=", other_move.id)]))

"""The e-CF reads its facts from native Odoo records instead of duplicate fields."""

import json
from unittest.mock import patch

from odoo import Command
from odoo.addons.l10n_do_fiscal.tests.common import fake_taxpayer_directory, taxpayer_response
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from ..mapping.values import UNITS
from .common import connect_signed_in, dominican_company, fake_timbro


@tagged("post_install", "-at_install")
class TimbroDocumentFactsTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env, cls.company, cls.journal, cls.tax = dominican_company(cls.env)
        cls.consumer = cls.company.l10n_do_final_consumer_partner_id

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        connect_signed_in(self.company)

    def _sale(self, lines=None, partner=None, **values):
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": (partner or self.consumer).id,
                "invoice_line_ids": lines
                or [Command.create({"name": "Café", "quantity": 1, "price_unit": 100, "tax_ids": self.tax.ids})],
                **values,
            }
        )

    def _request(self, move):
        move.action_post()
        row = self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])
        return json.loads(row.payload_json)

    def test_the_unit_comes_from_the_line_unit_of_measure(self):
        line = {"quantity": 2, "price_unit": 50, "tax_ids": self.tax.ids}
        move = self._sale(
            [
                Command.create({**line, "name": "Arroz", "product_uom_id": self.env.ref("uom.product_uom_kgm").id}),
                Command.create({**line, "name": "Asesoría", "product_uom_id": self.env.ref("uom.product_uom_hour").id}),
                Command.create({**line, "name": "Huevos", "product_uom_id": self.env.ref("uom.product_uom_dozen").id}),
            ]
        )
        request = self._request(move)
        # A unit of measure without a DGII unit, such as the dozen, is reported as a unit.
        self.assertEqual([item["unit"] for item in request["items"]], ["kilogram", "hour", "unit"])
        self.assertEqual([item["quantity"] for item in request["items"]], ["2.00"] * 3)

    def _taxpayer(self, **values):
        return self.env["res.partner"].create(
            {"name": "Ministerio", "vat": "101010101", "country_id": self.env.ref("base.do").id, **values}
        )

    def _government_sale(self, ref, **values):
        return self._sale(
            partner=self._taxpayer(),
            ref=ref,
            **values,
            l10n_latam_document_type_id=self.env["l10n_latam.document.type"]._timbro_for_code("45").id,
            l10n_do_government_entity_kind="central_government",
            l10n_do_government_authority_reference="Ley 340-06",
        )

    def test_the_customer_reference_is_the_e45_purchase_order_number(self):
        request = self._request(self._government_sale(" OC-2026-0042 "))
        self.assertEqual(request["buyer"]["purchaseOrderNumber"], "OC-2026-0042")

        with self.assertRaisesRegex(UserError, "up to 20 characters"):
            self._government_sale("Orden de compra 2026-000042").action_post()

        # Invoiced sales orders without a customer reference carry their own names
        # as the reference; those are the seller's numbers, not a purchase order.
        request = self._request(self._government_sale("S00042", invoice_origin="S00042"))
        self.assertNotIn("purchaseOrderNumber", request["buyer"])
        request = self._request(self._government_sale("S00043, S00044", invoice_origin="S00044, S00043"))
        self.assertNotIn("purchaseOrderNumber", request["buyer"])
        request = self._request(self._government_sale("OC-2026-0044", invoice_origin="S00045"))
        self.assertEqual(request["buyer"]["purchaseOrderNumber"], "OC-2026-0044")

        # Timbro carries the purchase order number only on E45.
        request = self._request(self._sale(partner=self._taxpayer(), ref="OC-2026-0043"))
        self.assertEqual(request["type"], "E31")
        self.assertNotIn("purchaseOrderNumber", request["buyer"])

    def _accepted_sale(self):
        move = self._sale(partner=self._taxpayer(name="Cliente con RNC"))
        move.action_post()
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.assertEqual(move.timbro_invoice_status, "accepted")
        return move

    def test_the_credit_note_wizard_fills_the_correction(self):
        invoice = self._accepted_sale()
        wizard = (
            self.env["account.move.reversal"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"journal_id": invoice.journal_id.id, "reason": "Devolución de mercancía"})
        )
        self.assertTrue(wizard.l10n_do_adjustment_applies)
        self.assertEqual(wizard.l10n_do_adjustment_correction, "cancel")
        note = self.env["account.move"].browse(wizard.refund_moves()["res_id"])
        self.assertEqual(note.l10n_do_adjustment_correction, "cancel")
        self.assertEqual(note.l10n_do_adjustment_reason, "Devolución de mercancía")

        request = self._request(note)
        self.assertEqual(request["type"], "E34")
        self.assertEqual((request["modificationCode"], request["reason"]), ("1", "Devolución de mercancía"))

    def test_the_debit_note_wizard_fills_the_correction(self):
        invoice = self._accepted_sale()
        wizard = (
            self.env["account.debit.note"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"reason": "Flete omitido", "copy_lines": True})
        )
        self.assertTrue(wizard.l10n_do_adjustment_applies)
        note = self.env["account.move"].browse(wizard.create_debit()["res_id"])
        self.assertEqual(note.l10n_do_adjustment_correction, "correct_amounts")
        self.assertEqual(note.l10n_do_adjustment_reason, "Flete omitido")

    def test_the_payment_type_follows_the_due_date(self):
        self.assertEqual(self._request(self._sale())["paymentTerms"], {"type": "immediate"})

        credit = self._sale(
            invoice_date="2026-10-01", invoice_payment_term_id=self.env.ref("account.account_payment_term_30days").id
        )
        self.assertEqual(self._request(credit)["paymentTerms"], {"type": "credit", "dueOn": "2026-10-31"})

        # Nothing to pay is a free delivery, which the DGII allows on an E32 but not on an E31.
        gift = [Command.create({"name": "Muestra", "quantity": 1, "price_unit": 0, "tax_ids": self.tax.ids})]
        self.assertEqual(self._request(self._sale(gift))["paymentTerms"], {"type": "free"})
        request = self._request(self._sale(gift, partner=self._taxpayer()))
        self.assertEqual((request["type"], request["paymentTerms"]), ("E31", {"type": "immediate"}))

    def test_one_buyer_identity_decides_the_buyer_and_the_offered_types(self):
        do, us = self.env.ref("base.do"), self.env.ref("base.us")
        cases = {
            "automatic": ("101010101", do, {"domestic"}, False, set()),
            "foreign": ("P-1", self.env["res.country"], {"foreign"}, True, {"46"}),
            "special_regime": ("101010101", do, {"domestic"}, False, {"44"}),
            "foreign_diplomat": ("D-7", us, {"foreign_diplomat"}, True, {"44", "46"}),
        }
        for identity, (vat, country, kinds, foreign, offered) in cases.items():
            with self.subTest(identity=identity):
                partner = self._taxpayer(name=identity, vat=vat, country_id=country.id, l10n_do_buyer_identity=identity)
                self.assertEqual(partner._l10n_do_is_foreign_buyer(), foreign)
                buyer = self.env["account.move"]._timbro_buyer_snapshot(partner)
                self.assertIn(buyer.get("identity_kind", "domestic"), kinds)
                codes = set(self._sale(partner=partner)._timbro_conditional_sale_document_types().mapped("code"))
                self.assertEqual(codes - {"45"}, offered)
        abroad = self._taxpayer(name="Abroad", vat="X-9", country_id=us.id)
        self.assertTrue(abroad._l10n_do_is_foreign_buyer())

    def test_an_accepted_e45_keeps_its_customer_reference(self):
        move = self._government_sale(False)
        move.action_post()
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.assertEqual(move.timbro_invoice_status, "accepted")
        move.ref = " "
        with self.assertRaisesRegex(UserError, "cannot be changed"):
            move.ref = "OC-2026-0099"

    def test_a_unit_carries_only_a_dgii_unit_that_timbro_issues(self):
        codes = {code for code, _label in self.env["uom.uom"]._fields["l10n_do_unit_code"].selection}
        self.assertEqual(codes, {code for code in UNITS if code.isdigit()})
        self.assertEqual(self.env.ref("uom.product_uom_litre").l10n_do_unit_code, "24")
        self.assertEqual(self.env.ref("uom.product_uom_hour").l10n_do_unit_code, "19")

    def test_the_note_reason_fits_the_dgii_limit(self):
        invoice = self._accepted_sale()
        with self.assertRaisesRegex(ValidationError, "90 characters"):
            self.env["account.move.reversal"].with_context(active_model="account.move", active_ids=invoice.ids).create(
                {"journal_id": invoice.journal_id.id, "reason": "x" * 91}
            )
        with self.assertRaisesRegex(ValidationError, "90 characters"):
            self.env["account.debit.note"].with_context(active_model="account.move", active_ids=invoice.ids).create(
                {"reason": "x" * 91}
            )

    def test_a_purchase_receipt_states_the_withholdings_its_payment_will_make(self):
        chart = self.env["account.chart.template"].with_company(self.company)
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "purchase")], limit=1
        )
        journal.l10n_latam_use_documents = True
        service = self.env["product.product"].create({"name": "Honorarios", "type": "service"})
        taxes = chart.ref("tax_18_purch_serv") | chart.ref("ret_100_tax_person") | chart.ref("ret_15_income_person")
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": journal.id,
                "partner_id": self.env["res.partner"].create({"name": "Plomero", "vat": "00100000008"}).id,
                "invoice_date": "2026-10-01",
                "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code("41").id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": service.id,
                            "product_uom_id": self.env.ref("uom.product_uom_hour").id,
                            "quantity": 1,
                            "price_unit": 1000,
                            "tax_ids": [Command.set(taxes.ids)],
                        }
                    )
                ],
            }
        )
        # The bill books no withholding; its payment will withhold it, and the E41 states it now.
        self.assertEqual((bill.amount_total, bill.withholding_total_amount_currency), (1180, 330))
        [item] = self._request(bill)["items"]
        self.assertEqual(item["unit"], "hour")
        self.assertEqual(item["withholding"], {"itbisAmount": "180.00", "incomeTaxAmount": "150.00"})

    def test_the_customer_proposes_the_e_cf_type(self):
        us = self.env.ref("base.us")
        cases = {
            "31": self._taxpayer(),
            "45": self._taxpayer(l10n_do_default_document="government"),
            # A customer abroad, such as a tourist, gets a consumer invoice unless their default says Export.
            "32": self._taxpayer(vat="X-9", country_id=us.id),
            "46": self._taxpayer(vat="X-9", country_id=us.id, l10n_do_default_document="export"),
        }
        for code, partner in cases.items():
            with self.subTest(code=code):
                self.assertEqual(self._sale(partner=partner).l10n_latam_document_type_id.code, code)
        # A changed tax ID clears a default it no longer supports instead of blocking the change.
        government = cases["45"]
        government.vat = False
        self.assertFalse(government.l10n_do_default_document)
        # A natural person's RNC is their cédula, also when it is recorded only as an identifier.
        person = self._taxpayer(vat=False, additional_identifiers={"DO_CEDULA": "00113918205"})
        self.assertEqual(self.env["account.move"]._timbro_buyer_snapshot(person)["tax_id"], "00113918205")

    def test_a_draft_e45_takes_the_entity_and_reference_from_the_customer(self):
        e45 = self.env["l10n_latam.document.type"]._timbro_for_code("45")
        ministry = self._taxpayer(l10n_do_government_entity_kind="central_government")
        move = self._sale(partner=ministry)
        self.assertFalse(move.l10n_do_government_entity_kind)
        move.l10n_latam_document_type_id = e45
        self.assertEqual(
            (move.l10n_do_government_entity_kind, move.l10n_do_government_authority_reference),
            ("central_government", "DGII RNC 101010101"),
        )
        # The user can override them on the draft.
        move.l10n_do_government_authority_reference = "Ley 340-06"
        self.assertEqual(move.l10n_do_government_authority_reference, "Ley 340-06")
        # Another government customer brings its own facts.
        move.partner_id = self._taxpayer(
            name="Seguridad Social",
            l10n_do_government_entity_kind="social_security",
            l10n_do_default_document="government",
        )
        self.assertEqual(
            (move.l10n_do_government_entity_kind, move.l10n_do_government_authority_reference),
            ("social_security", "DGII RNC 101010101"),
        )


@tagged("post_install", "-at_install")
class TaxpayerDirectoryDocumentTests(TransactionCase):
    def test_a_directory_result_clears_an_export_default_it_makes_ineligible(self):
        env, _company, _journal, _tax = dominican_company(self.env)
        partner = env["res.partner"].create({"name": "Importadora", "vat": "X-9", "country_id": env.ref("base.us").id})
        partner.l10n_do_default_document = "export"
        with fake_taxpayer_directory({"131793916": taxpayer_response()}):
            [taxpayer] = env["res.partner"].l10n_do_taxpayer_lookup("131793916")["taxpayers"]
        partner.write(taxpayer["values"])
        self.assertRecordValues(
            partner, [{"vat": "131793916", "l10n_do_default_document": False, "l10n_do_dgii_status": "ACTIVO"}]
        )
        self.assertIn("Comprobante para Exportaciones no longer applies", partner.message_ids[0].body)
        self.assertEqual(partner.l10n_do_document_prefixes["e"][0], "E31")

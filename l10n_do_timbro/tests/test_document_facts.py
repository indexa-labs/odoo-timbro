"""The e-CF reads its facts from native Odoo records instead of duplicate fields."""

import json
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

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

    def _purchase_receipt(self, service):
        chart = self.env["account.chart.template"].with_company(self.company)
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "purchase")], limit=1
        )
        if not journal.l10n_latam_use_documents:
            journal.l10n_latam_use_documents = True
        taxes = chart.ref("tax_18_purch_serv") | chart.ref("ret_100_tax_person") | chart.ref("ret_15_income_person")
        return self.env["account.move"].create(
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

    def test_a_purchase_receipt_states_the_withholdings_its_payment_will_make(self):
        bill = self._purchase_receipt(self.env["product.product"].create({"name": "Honorarios", "type": "service"}))
        # The bill books no withholding; its payment will withhold it, and the E41 states it now.
        self.assertEqual((bill.amount_total, bill.withholding_total_amount_currency), (1180, 330))
        [item] = self._request(bill)["items"]
        self.assertEqual(item["unit"], "hour")
        self.assertEqual(item["withholding"], {"itbisAmount": "180.00", "incomeTaxAmount": "150.00"})

    def test_a_purchase_item_is_named_by_its_product_and_described_by_its_purchase_description(self):
        service = self.env["product.product"].create(
            {
                "name": "Plomería",
                "type": "service",
                "default_code": "SRV-PLOM",
                "description_purchase": "Reparación de tuberías y cambio de llaves del local.",
            }
        )
        bill = self._purchase_receipt(service)
        self.assertEqual(bill.invoice_line_ids.name, service.description_purchase)
        [item] = self._request(bill)["items"]
        self.assertEqual(item["description"], "Plomería")
        self.assertEqual(item["additionalDescription"], service.description_purchase)
        self.assertEqual(item["itemCodes"], [{"typeCode": "Interna", "code": "SRV-PLOM"}])

    def _purchase_goods_e41(self, withholding_tax):
        chart = self.env["account.chart.template"].with_company(self.company)
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "purchase")], limit=1
        )
        if not journal.l10n_latam_use_documents:
            journal.l10n_latam_use_documents = True
        exempt_tax = chart.ref("tax_0_purch")
        cattle = self.env["product.product"].create({"name": "Ganado bovino", "type": "consu"})
        return self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": journal.id,
                "partner_id": self.env["res.partner"].create({"name": "Ganadero", "vat": "00100000008"}).id,
                "invoice_date": "2026-10-01",
                "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code("41").id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": cattle.id,
                            "quantity": 1,
                            "price_unit": 1000,
                            "tax_ids": [Command.set((exempt_tax | withholding_tax).ids)],
                        }
                    )
                ],
            }
        )

    def test_e41_maps_1_pct_bovine_goods_isr_and_rejects_service_isr_on_goods(self):
        chart = self.env["account.chart.template"].with_company(self.company)
        bovine_tax = chart.ref("l10n_do_fiscal_ret_1_income_bovine")
        bovine_bill = self._purchase_goods_e41(bovine_tax)
        [item] = self._request(bovine_bill)["items"]
        self.assertEqual(item["kind"], "good")
        self.assertEqual(item["withholding"], {"itbisAmount": "0.00", "incomeTaxAmount": "10.00"})

        service_isr = chart.ref("ret_15_income_person")
        service_isr_bill = self._purchase_goods_e41(service_isr)
        with self.assertRaisesRegex(UserError, "applies only to services"):
            service_isr_bill.action_post()

    def test_e41_on_secured_purchase_journal_skips_manual_supplier_ncf_validation(self):
        chart = self.env["account.chart.template"].with_company(self.company)
        journal = self.env["account.journal"].create(
            {
                "name": "Secured Purchases",
                "code": "SPRC",
                "type": "purchase",
                "company_id": self.company.id,
                "l10n_latam_use_documents": True,
                "restrict_mode_hash_table": True,
            }
        )
        exempt_tax = chart.ref("tax_0_purch")
        bovine_tax = chart.ref("l10n_do_fiscal_ret_1_income_bovine")
        cattle = self.env["product.product"].create({"name": "Ganado bovino", "type": "consu"})
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": journal.id,
                "partner_id": self.env["res.partner"].create({"name": "Ganadero", "vat": "00100000008"}).id,
                "invoice_date": "2026-10-01",
                "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]._timbro_for_code("41").id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": cattle.id,
                            "quantity": 1,
                            "price_unit": 1000,
                            "tax_ids": [Command.set((exempt_tax | bovine_tax).ids)],
                        }
                    )
                ],
            }
        )
        self.assertFalse(bill._l10n_do_fiscal_is_manual_supplier_ncf())
        bill.action_post()
        self.assertEqual(bill.state, "posted")
        self.assertTrue(bill.name.startswith("SPRC/"))
        self.assertEqual(bill.timbro_invoice_status, "queued")
        self.assertEqual(bill.timbro_mode, "test")

    def test_e41_refuses_active_registered_and_electronic_suppliers(self):
        bovine_tax = (
            self.env["account.chart.template"].with_company(self.company).ref("l10n_do_fiscal_ret_1_income_bovine")
        )
        active_bill = self._purchase_goods_e41(bovine_tax)
        active_bill.partner_id.l10n_do_dgii_status = "ACTIVO"
        with self.assertRaisesRegex(UserError, "active with the DGII"):
            active_bill.action_post()

        electronic_bill = self._purchase_goods_e41(bovine_tax)
        electronic_bill.partner_id.write({"l10n_do_dgii_status": "ACTIVO", "l10n_do_dgii_electronic_issuer": True})
        with self.assertRaisesRegex(UserError, "issues electronic invoices"):
            electronic_bill.action_post()

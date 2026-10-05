# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import hashlib
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4
from xml.etree import ElementTree

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged
from timbro_invoices import testing

from ..models import client as client_model
from ..models import received_response as received_response_model
from ..models import received_xml as received_xml_model
from ..models.client import TimbroRefusal
from ..models.outbox import LeaseLost
from .common import connect_timbro


def signed_xml(fiscal_number="E310000000123", *, modified_fiscal_number=None, modification_code="1"):
    modified_document = ""
    if modified_fiscal_number:
        modified_document = (
            f"<NCFModificado>{modified_fiscal_number}</NCFModificado>"
            f"<CodigoModificacion>{modification_code}</CodigoModificacion>"
        )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
    <ECF><Encabezado><IdDoc>
      <TipoeCF>{fiscal_number[1:3]}</TipoeCF><eNCF>{fiscal_number}</eNCF>{modified_document}
      <IndicadorMontoGravado>0</IndicadorMontoGravado>
    </IdDoc><Emisor>
      <RNCEmisor>101010101</RNCEmisor><RazonSocialEmisor>Proveedor Uno</RazonSocialEmisor>
      <FechaEmision>10-09-2026</FechaEmision>
    </Emisor><Comprador>
      <RNCComprador>131793916</RNCComprador><RazonSocialComprador>INDEXA SRL</RazonSocialComprador>
      <NumeroOrdenCompra>PO-2026-17</NumeroOrdenCompra>
    </Comprador><Totales>
      <MontoGravadoTotal>100.00</MontoGravadoTotal><TotalITBIS>18.00</TotalITBIS>
      <MontoTotal>118.00</MontoTotal>
    </Totales></Encabezado><DetallesItems><Item>
      <NumeroLinea>1</NumeroLinea><IndicadorFacturacion>1</IndicadorFacturacion>
      <NombreItem>Consultoria</NombreItem><IndicadorBienoServicio>2</IndicadorBienoServicio>
      <CantidadItem>1.00</CantidadItem><PrecioUnitarioItem>100.0000</PrecioUnitarioItem>
      <MontoItem>100.00</MontoItem>
    </Item></DetallesItems><FechaHoraFirma>10-09-2026 12:13:14</FechaHoraFirma></ECF>""".encode()


@tagged("post_install", "-at_install")
class ReceivedDocumentTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "name": "INDEXA SRL",
                "vat": "131793916",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
            }
        )
        connect_timbro(cls.company, timbro_source_connection_id="50000000-0000-4000-8000-000000000005")
        cls.partner = cls.env["res.partner"].create(
            {
                "name": "Proveedor Uno",
                "vat": "101010101",
                "supplier_rank": 1,
                "company_id": cls.company.id,
            }
        )
        cls.expense = cls.env["account.account"].search(
            [
                ("account_type", "in", ("expense", "expense_depreciation", "expense_direct_cost")),
                ("company_ids", "in", cls.company.ids),
            ],
            limit=1,
        )
        cls.tax = cls.env["account.tax"].create(
            {
                "name": "ITBIS compras 18 Timbro",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "purchase",
                "price_include": False,
                "company_id": cls.company.id,
                "l10n_do_fiscal_tax_treatment": "itbis_18",
            }
        )
        cls.product = cls.env["product.product"].create({"name": "Producto para mapear comprobantes recibidos"})
        cls.manager = (
            cls.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Responsable Timbro",
                    "login": "responsable-timbro-recepcion",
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
        cls.account_user = (
            cls.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Contable sin acceso a recepción Timbro",
                    "login": "contable-sin-acceso-recepcion-timbro",
                    "company_id": cls.company.id,
                    "company_ids": [Command.set(cls.company.ids)],
                    "group_ids": [Command.set([cls.env.ref("account.group_account_user").id])],
                }
            )
        )

    @classmethod
    def summary(
        cls,
        *,
        response_status="pending",
        fiscal_number="E310000000123",
        reception_id="10000000-0000-4000-8000-000000000001",
    ):
        return {
            "id": reception_id,
            "environment": "sandbox",
            "eNcf": fiscal_number,
            "state": "received",
            "issuerTaxId": "101010101",
            "buyerTaxId": "131793916",
            "receivedAt": "2026-09-10T12:13:15Z",
            "commercialResponse": {
                "status": response_status,
                "submissionState": "submitted" if response_status != "pending" else None,
                "recordedAt": "2026-09-10T12:15:00Z" if response_status != "pending" else None,
                "motive": None,
            },
        }

    def _sync_and_hydrate(
        self,
        *,
        fiscal_number="E310000000123",
        modified_fiscal_number=None,
        expect_matched_partner=True,
        xml=None,
    ):
        summary = self.summary(
            fiscal_number=fiscal_number,
            reception_id=f"10000000-0000-4000-8000-{fiscal_number[-12:]}",
        )

        class FakeClient:
            @property
            def received_documents(inner_self):
                return inner_self

            def list(inner_self, **kwargs):
                return {"object": "list", "data": [summary], "hasMore": False, "nextCursor": None}

            def retrieve(inner_self, reception_id):
                return {**summary, "notReceivedReason": None, "receivedXmlSha256": digest}

            def download_xml(inner_self, reception_id):
                return testing.received_document_download(xml)

        xml = xml or signed_xml(fiscal_number, modified_fiscal_number=modified_fiscal_number)
        digest = hashlib.sha256(xml).hexdigest()
        model = self.env["l10n_do_timbro.received_document"]
        self.assertEqual(model._sync_company_page(self.company, client=FakeClient()), 1)
        document = model.search([("company_id", "=", self.company.id)])
        if expect_matched_partner:
            self.assertEqual(document.partner_id, self.partner)
        document.sudo().with_context(l10n_do_timbro_received_internal=True).write(
            {
                "hydration_state": "processing",
                "hydration_resume_state": "metadata_pending",
                "lease_token": "metadata-lease",
                "lease_until": fields.Datetime.now() + timedelta(minutes=5),
            }
        )
        document.flush_recordset()
        document._hydrate_claimed(client=FakeClient())
        self.assertEqual(document.hydration_state, "artifact_pending")
        document.sudo().with_context(l10n_do_timbro_received_internal=True).write(
            {
                "hydration_state": "processing",
                "hydration_resume_state": "artifact_pending",
                "lease_token": "artifact-lease",
                "lease_until": fields.Datetime.now() + timedelta(minutes=5),
            }
        )
        document.flush_recordset()
        document._hydrate_claimed(client=FakeClient())
        self.assertEqual(document.hydration_state, "ready")
        return document, FakeClient()

    def _mapped_supplier_xml(self):
        self.product.with_company(self.company).property_account_expense_id = self.expense
        self.env["product.supplierinfo"].create(
            {
                "partner_id": self.partner.id,
                "product_tmpl_id": self.product.product_tmpl_id.id,
                "product_code": "CONSULTORIA-1",
                "company_id": self.company.id,
            }
        )
        return signed_xml().replace(
            b"<NombreItem>",
            b"<TablaCodigosItem><CodigosItem><TipoCodigo>Interna</TipoCodigo>"
            b"<CodigoItem>CONSULTORIA-1</CodigoItem></CodigosItem></TablaCodigosItem><NombreItem>",
        )

    def test_unknown_submission_state_is_rejected_for_pending_response(self):
        summary = self.summary()
        summary["commercialResponse"]["submissionState"] = "futureState"

        with self.assertRaises(TimbroRefusal) as error:
            self.env["l10n_do_timbro.received_document"]._summary_values(self.company, summary)

        self.assertEqual(error.exception.code, "received_document_response_invalid")

    def test_deterministic_reception_creates_one_native_draft_without_commercial_acceptance(self):
        document, _client = self._sync_and_hydrate(xml=self._mapped_supplier_xml())
        bill = document.vendor_bill_id
        self.assertTrue(bill)
        self.assertEqual(bill.state, "draft")
        self.assertEqual(bill.amount_total, 118)
        self.assertEqual(bill.invoice_line_ids.product_id, self.product)
        self.assertEqual(document.response_status, "pending")
        self.assertFalse(document.response_outbox_id)
        self.assertEqual(document.with_user(self.manager).action_create_vendor_bill()["res_id"], bill.id)
        self.assertEqual(len(document.vendor_bill_ids), 1)

    def test_unmapped_reception_remains_available_for_manual_review(self):
        document, _client = self._sync_and_hydrate()
        self.assertFalse(document.vendor_bill_id)
        self.assertEqual(document.hydration_state, "ready")
        self.assertEqual(document.line_ids.mapping_state, "needs_mapping")
        self.assertEqual(document.response_status, "pending")

    def test_signed_total_mismatch_keeps_received_evidence_without_orphan_bill(self):
        self.tax.amount = 17
        xml = self._mapped_supplier_xml()
        before = self.env["account.move"].search_count([])
        document, _client = self._sync_and_hydrate(xml=xml)
        self.assertEqual(document.hydration_state, "ready")
        self.assertTrue(document.xml_attachment_id)
        self.assertFalse(document.vendor_bill_id)
        self.assertEqual(document.last_error_code, "vendor_bill_review_required")
        self.assertEqual(self.env["account.move"].search_count([]), before)

    def _map_received_lines(self, document):
        document.line_ids.with_user(self.manager).write(
            {
                "account_id": self.expense.id,
                "tax_ids": [Command.set(self.tax.ids)],
            }
        )

    def _mapping_values(self, product=None):
        product = product or self.product
        return {
            "product_id": product.id,
            "product_uom_id": product.uom_id.id,
            "account_id": self.expense.id,
            "tax_ids": [Command.set(self.tax.ids)],
            "include_in_bill": True,
        }

    def _received_line(self, company, partner, item_code, fiscal_number, *, item_codes=None):
        document = (
            self.env["l10n_do_timbro.received_document"]
            .sudo()
            .with_context(
                l10n_do_timbro_received_internal=True,
            )
            .create(
                {
                    "company_id": company.id,
                    "source_connection_id": str(uuid4()),
                    "fiscal_reception_id": str(uuid4()),
                    "environment": "sandbox",
                    "fiscal_number": fiscal_number,
                    "document_type": "31",
                    "reception_state": "received",
                    "received_at": fields.Datetime.now(),
                    "issuer_tax_id": "101010101",
                    "buyer_tax_id": company.vat,
                    "response_status": "pending",
                    "hydration_state": "ready",
                    "issued_on": fields.Date.today(),
                    "currency_id": company.currency_id.id,
                    "partner_id": partner.id,
                }
            )
        )
        values = {
            "received_document_id": document.id,
            "currency_id": company.currency_id.id,
            "line_number": 1,
            "item_code": item_code,
            "item_name": "Servicio recibido",
            "quantity_text": "1",
            "quantity": 1,
            "unit_price_text": "100",
            "unit_price": 100,
            "discount_text": "0",
            "surcharge_text": "0",
            "billing_indicator": "4",
            "amount_text": "100",
            "amount": 100,
        }
        if item_codes is not None:
            values["item_codes"] = item_codes
        return (
            self.env["l10n_do_timbro.received_document_line"]
            .sudo()
            .with_context(l10n_do_timbro_received_internal=True)
            .create(values)
        )

    def _supplier_info(self, product, partner, company, product_code):
        return (
            self.env["product.supplierinfo"]
            .with_company(company)
            .create(
                {
                    "partner_id": partner.id,
                    "product_tmpl_id": product.product_tmpl_id.id,
                    "product_id": product.id,
                    "product_code": product_code,
                    "company_id": company.id,
                }
            )
        )

    def _create_original_vendor_bill(
        self,
        fiscal_number,
        *,
        currency=None,
        partner=None,
        posted=True,
        latam_document_fields=False,
    ):
        currency = currency or self.company.currency_id
        journal = self.env["account.journal"].search(
            [
                ("type", "=", "purchase"),
                ("company_id", "=", self.company.id),
            ],
            limit=1,
        )
        values = {
            "move_type": "in_invoice",
            "company_id": self.company.id,
            "journal_id": journal.id,
            "invoice_date": fields.Date.today(),
            "partner_id": (partner or self.partner).id,
            "currency_id": currency.id,
            "ref": "" if latam_document_fields else fiscal_number,
            "invoice_line_ids": [
                Command.create(
                    {
                        "name": "Factura original del proveedor",
                        "account_id": self.expense.id,
                        "quantity": 1,
                        "price_unit": 100,
                        "tax_ids": [Command.set(self.tax.ids)],
                    }
                )
            ],
        }
        if latam_document_fields:
            self.company.account_fiscal_country_id = self.env.ref("base.do")
            tax_group = self.env["account.tax.group"].create(
                {
                    "name": "ITBIS compras República Dominicana",
                    "company_id": self.company.id,
                    "country_id": self.company.account_fiscal_country_id.id,
                }
            )
            self.tax.write(
                {
                    "country_id": self.company.account_fiscal_country_id.id,
                    "tax_group_id": tax_group.id,
                }
            )
            journal.l10n_latam_use_documents = True
            values.update(
                {
                    "l10n_latam_document_type_id": self.env["l10n_latam.document.type"]
                    ._timbro_for_code(fiscal_number[1:3])
                    .id,
                    "l10n_latam_document_number": fiscal_number[3:],
                }
            )
        bill = self.env["account.move"].with_company(self.company).create(values)
        if posted:
            bill.action_post()
        return bill

    def test_signed_item_code_parser_preserves_xml10_whitespace_and_c1_values(self):
        item = ElementTree.fromstring(
            "<Item><TablaCodigosItem><CodigosItem><TipoCodigo>IN&#x85;terna&#x9;&#xA;</TipoCodigo>"
            "<CodigoItem>SKU&#xD;42-é</CodigoItem></CodigosItem></TablaCodigosItem></Item>"
        )
        self.assertEqual(
            received_xml_model._parse_item_codes(item),
            [{"type_code": "IN\u0085terna\t\n", "code": "SKU\r42-é"}],
        )
        for invalid in ("bad\u000bvalue", "bad\ud800value", "bad\ufffevalue"):
            with self.subTest(invalid=invalid):
                invalid_item = ElementTree.Element("Item")
                table = ElementTree.SubElement(invalid_item, "TablaCodigosItem")
                entry = ElementTree.SubElement(table, "CodigosItem")
                ElementTree.SubElement(entry, "TipoCodigo").text = "Interna"
                ElementTree.SubElement(entry, "CodigoItem").text = invalid
                with self.assertRaisesRegex(received_xml_model.ReceivedXmlError, "item-code table is invalid"):
                    received_xml_model._parse_item_codes(invalid_item)

    def test_repeated_delivery_creates_one_inbox_entry_artifact_and_bill(self):
        document, client = self._sync_and_hydrate()
        model = self.env["l10n_do_timbro.received_document"]
        model._sync_company_page(self.company, client=client)
        self.assertEqual(model.search_count([("company_id", "=", self.company.id)]), 1)
        self.assertEqual(len(document.line_ids), 1)
        self.assertEqual(document.xml_attachment_id.raw.content, signed_xml())

        document.line_ids.with_user(self.manager).write(
            {
                "account_id": self.expense.id,
                "tax_ids": [Command.set(self.tax.ids)],
            }
        )
        first_action = document.with_user(self.manager).action_create_vendor_bill()
        document.invalidate_recordset(["vendor_bill_ids", "vendor_bill_id"])
        first_bill = document.vendor_bill_id
        second_action = document.with_user(self.manager).action_create_vendor_bill()
        self.assertEqual(first_action["res_id"], first_bill.id)
        self.assertEqual(second_action["res_id"], first_bill.id)
        self.assertEqual(len(document.vendor_bill_ids), 1)
        self.assertEqual(first_bill.timbro_received_document_id, document)
        self.assertEqual(first_bill.ref, "E310000000123")
        self.assertEqual(first_bill.l10n_latam_document_number, "0000000123")
        self.assertEqual(first_bill.amount_total, 118)
        self.assertEqual(first_bill.state, "draft")
        self.assertEqual(first_bill.invoice_line_ids.timbro_received_document_line_id, document.line_ids)
        self.assertEqual(first_bill.invoice_line_ids.product_uom_id.timbro_dgii_unit_code, "43")

    def test_vendor_bill_refuses_supplier_with_different_issuer_rnc(self):
        document, _client = self._sync_and_hydrate()
        wrong_supplier = self.env["res.partner"].create(
            {
                "name": "Proveedor con otro RNC",
                "vat": "101234567",
                "supplier_rank": 1,
                "company_id": self.company.id,
            }
        )
        document.with_user(self.manager).write({"partner_id": wrong_supplier.id})
        self._map_received_lines(document)

        with self.assertRaisesRegex(ValidationError, "The supplier tax ID does not match this e-CF"):
            document.with_user(self.manager).with_context(lang="en_US").action_create_vendor_bill()

        self.env["res.lang"]._activate_lang("es_ES")
        self.env["ir.module.module"].search(
            [
                ("name", "=", "l10n_do_timbro"),
            ]
        )._update_translations(filter_lang="es_ES")
        with self.assertRaisesRegex(ValidationError, "El RNC del proveedor no coincide con este e-CF"):
            document.with_user(self.manager).with_context(lang="es_ES").action_create_vendor_bill()

        self.assertFalse(document.vendor_bill_id)
        self.assertEqual(
            self.env["account.move"].search_count(
                [
                    ("timbro_received_document_id", "=", document.id),
                ]
            ),
            0,
        )

    def test_vendor_bill_accepts_matching_commercial_supplier_for_invoice_contact(self):
        document, _client = self._sync_and_hydrate()
        supplier = self.env["res.partner"].create(
            {
                "name": "Proveedor con contacto de facturación",
                "is_company": True,
                "vat": "101010101",
                "supplier_rank": 1,
                "company_id": self.company.id,
            }
        )
        invoice_contact = self.env["res.partner"].create(
            {
                "name": "Contacto de facturación",
                "parent_id": supplier.id,
                "type": "invoice",
            }
        )
        document.with_user(self.manager).write({"partner_id": invoice_contact.id})
        self._map_received_lines(document)

        action = document.with_user(self.manager).action_create_vendor_bill()
        bill = self.env["account.move"].browse(action["res_id"])

        self.assertEqual(invoice_contact.commercial_partner_id, supplier)
        self.assertEqual(invoice_contact.vat, supplier.vat)
        self.assertEqual(bill.partner_id, invoice_contact)
        self.assertEqual(bill.company_id, self.company)
        self.assertEqual(bill.timbro_received_document_id, document)
        self.assertEqual(bill.state, "draft")

    def test_vendor_credit_note_links_exact_posted_original_and_reuses_it(self):
        original_number = "E310000000456"
        original = self._create_original_vendor_bill(original_number)
        document, _client = self._sync_and_hydrate(
            fiscal_number="E340000000789",
            modified_fiscal_number=original_number,
        )
        self._map_received_lines(document)

        self.assertEqual(document.modified_fiscal_number, original_number)
        first_action = document.with_user(self.manager).action_create_vendor_bill()
        document.invalidate_recordset(["vendor_bill_ids", "vendor_bill_id"])
        credit = document.vendor_bill_id
        second_action = document.with_user(self.manager).action_create_vendor_bill()

        self.assertEqual(first_action["res_id"], credit.id)
        self.assertEqual(second_action["res_id"], credit.id)
        self.assertEqual(credit.move_type, "in_refund")
        self.assertEqual(credit.reversed_entry_id, original)
        self.assertEqual(credit.state, "draft")
        self.assertEqual(
            self.env["account.move"].search_count(
                [
                    ("timbro_received_document_id", "=", document.id),
                ]
            ),
            1,
        )

    def test_vendor_credit_note_resolves_native_latam_document_identity(self):
        original_number = "E310000000464"
        original = self._create_original_vendor_bill(
            original_number,
            latam_document_fields=True,
        )
        document, _client = self._sync_and_hydrate(
            fiscal_number="E340000000797",
            modified_fiscal_number=original_number,
        )
        self._map_received_lines(document)

        action = document.with_user(self.manager).action_create_vendor_bill()
        credit = self.env["account.move"].browse(action["res_id"])

        self.assertEqual(original.ref, "")
        self.assertEqual(credit.reversed_entry_id, original)

    def test_vendor_credit_note_without_original_is_refused_and_remains_recoverable(self):
        document, _client = self._sync_and_hydrate(
            fiscal_number="E340000000790",
            modified_fiscal_number="E310000000457",
        )
        self._map_received_lines(document)

        with self.assertRaisesRegex(ValidationError, "No se encontró la factura de proveedor"):
            document.with_user(self.manager).action_create_vendor_bill()

        self.assertTrue(document.exists())
        self.assertEqual(document.hydration_state, "ready")
        self.assertFalse(document.vendor_bill_id)

    def test_vendor_credit_note_refuses_ambiguous_originals(self):
        original_number = "E310000000458"
        self._create_original_vendor_bill(original_number)
        self._create_original_vendor_bill(original_number)
        document, _client = self._sync_and_hydrate(
            fiscal_number="E340000000791",
            modified_fiscal_number=original_number,
        )
        self._map_received_lines(document)

        with self.assertRaisesRegex(ValidationError, "Hay varias facturas de proveedor"):
            document.with_user(self.manager).action_create_vendor_bill()

        self.assertFalse(document.vendor_bill_id)

    def test_vendor_credit_note_refuses_original_from_another_supplier(self):
        original_number = "E310000000459"
        other_supplier = self.env["res.partner"].create(
            {
                "name": "Proveedor diferente",
                "vat": "101234567",
                "supplier_rank": 1,
                "company_id": self.company.id,
            }
        )
        self._create_original_vendor_bill(original_number, partner=other_supplier, posted=False)
        document, _client = self._sync_and_hydrate(
            fiscal_number="E340000000792",
            modified_fiscal_number=original_number,
        )
        self._map_received_lines(document)

        with self.assertRaisesRegex(ValidationError, "No se encontró la factura de proveedor"):
            document.with_user(self.manager).action_create_vendor_bill()

        self.assertFalse(document.vendor_bill_id)

    def test_vendor_credit_note_refuses_original_from_another_company(self):
        original_number = "E310000000460"
        document, _client = self._sync_and_hydrate(
            fiscal_number="E340000000793",
            modified_fiscal_number=original_number,
        )
        self._map_received_lines(document)
        shared_supplier = self.env["res.partner"].create(
            {
                "name": "Proveedor compartido",
                "vat": self.partner.vat,
                "supplier_rank": 1,
            }
        )
        document.with_user(self.manager).write({"partner_id": shared_supplier.id})
        other_company = self.env["res.company"].create(
            {
                "name": "Otro negocio",
                "country_id": self.env.ref("base.do").id,
                "currency_id": self.company.currency_id.id,
                "vat": "101850043",
            }
        )
        other_journal = self.env["account.journal"].create(
            {
                "name": "Compras otro negocio",
                "code": "VCB02",
                "type": "purchase",
                "company_id": other_company.id,
            }
        )
        self.env["account.move"].with_company(other_company).create(
            {
                "move_type": "in_invoice",
                "company_id": other_company.id,
                "journal_id": other_journal.id,
                "partner_id": shared_supplier.id,
                "currency_id": self.company.currency_id.id,
                "invoice_date": fields.Date.today(),
                "ref": original_number,
            }
        )
        self.manager.write({"company_ids": [Command.set([self.company.id, other_company.id])]})

        with self.assertRaisesRegex(ValidationError, "No se encontró la factura de proveedor"):
            document.with_user(self.manager).with_context(
                allowed_company_ids=[self.company.id, other_company.id],
            ).action_create_vendor_bill()

        self.assertFalse(document.vendor_bill_id)

    def test_vendor_credit_note_requires_a_posted_original(self):
        original_number = "E310000000461"
        self._create_original_vendor_bill(original_number, posted=False)
        document, _client = self._sync_and_hydrate(
            fiscal_number="E340000000794",
            modified_fiscal_number=original_number,
        )
        self._map_received_lines(document)

        with self.assertRaisesRegex(ValidationError, "debe estar publicada"):
            document.with_user(self.manager).action_create_vendor_bill()

        self.assertFalse(document.vendor_bill_id)

    def test_vendor_credit_note_requires_the_original_currency(self):
        original_number = "E310000000462"
        usd = self.env.ref("base.USD")
        self._create_original_vendor_bill(original_number, currency=usd)
        document, _client = self._sync_and_hydrate(
            fiscal_number="E340000000795",
            modified_fiscal_number=original_number,
        )
        self._map_received_lines(document)

        with self.assertRaisesRegex(ValidationError, "debe coincidir con la factura de proveedor"):
            document.with_user(self.manager).action_create_vendor_bill()

        self.assertFalse(document.vendor_bill_id)

    def test_vendor_credit_note_requires_received_document_access(self):
        document, _client = self._sync_and_hydrate(
            fiscal_number="E340000000796",
            modified_fiscal_number="E310000000463",
        )
        self._map_received_lines(document)

        with self.assertRaises(AccessError):
            document.with_user(self.account_user).action_create_vendor_bill()

        self.assertFalse(document.vendor_bill_id)

    def test_source_facts_are_rpc_immutable_but_mapping_remains_editable(self):
        document, _client = self._sync_and_hydrate()
        with self.assertRaises(AccessError):
            document.with_user(self.manager).write({"fiscal_number": "E310000000999"})
        with self.assertRaises(AccessError):
            document.line_ids.with_user(self.manager).write({"amount_text": "1.00"})
        with self.assertRaises(AccessError):
            document.line_ids.with_user(self.manager).write(
                {"item_codes": [{"type_code": "Interna", "code": "USER-EDITED"}]}
            )
        document.with_user(self.manager).write({"partner_id": self.partner.id})

    def test_received_line_mapping_is_editable_through_document_web_save(self):
        document, _client = self._sync_and_hydrate()
        line = document.line_ids
        values = self._mapping_values()

        document.with_user(self.manager).web_save(
            {"line_ids": [Command.update(line.id, values)]},
            {},
        )

        line = line.with_user(self.manager)
        self.assertEqual(line.product_id, self.product)
        self.assertEqual(line.product_uom_id, self.product.uom_id)
        self.assertEqual(line.account_id, self.expense)
        self.assertEqual(line.tax_ids, self.tax)
        self.assertTrue(line.include_in_bill)
        self.assertEqual(line.mapping_state, "ready")

        document.with_user(self.manager).action_create_vendor_bill()
        replacement = self.env["product.product"].create({"name": "Producto posterior a factura"})
        with self.assertRaises(UserError):
            document.with_user(self.manager).web_save(
                {"line_ids": [Command.update(line.id, {"product_id": replacement.id})]},
                {},
            )
        self.assertEqual(line.product_id, self.product)

    def test_received_document_web_save_rejects_non_mapping_and_foreign_line_commands(self):
        line = self._received_line(self.company, self.partner, "OWN", "E310000000128")
        document = line.received_document_id
        foreign_line = self._received_line(self.company, self.partner, "OTHER", "E310000000129")
        values = self._mapping_values()

        rejected_saves = [
            {"fiscal_number": "E310000000777", "line_ids": [Command.update(line.id, values)]},
            {"line_ids": [Command.update(line.id, {"amount_text": "1.00"})]},
            {"line_ids": [Command.update(line.id, {"received_document_id": foreign_line.received_document_id.id})]},
            {"line_ids": [Command.update(foreign_line.id, values)]},
            {"line_ids": [Command.create({})]},
            {"line_ids": [Command.delete(line.id)]},
            {"line_ids": [Command.unlink(line.id)]},
            {"line_ids": [Command.link(foreign_line.id)]},
            {"line_ids": [Command.clear()]},
            {"line_ids": [Command.set([line.id])]},
            {"line_ids": []},
        ]
        for write_values in rejected_saves:
            with self.subTest(values=write_values), self.assertRaises(AccessError):
                document.with_user(self.manager).web_save(write_values, {})

        self.assertEqual(document.fiscal_number, "E310000000128")
        self.assertEqual(line.amount_text, "100")
        self.assertFalse(line.product_id)
        self.assertFalse(foreign_line.product_id)

    def test_sync_cursor_is_bound_to_source_connection_and_environment(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_source_connection_id": "20000000-0000-4000-8000-000000000002",
                "timbro_received_sync_source_connection_id": "30000000-0000-4000-8000-000000000003",
                "timbro_received_sync_environment": "sandbox",
                "timbro_received_sync_cursor": "cursor-from-old-connection",
            }
        )
        seen = []

        class FakeClient:
            @property
            def received_documents(inner_self):
                return inner_self

            def list(inner_self, **kwargs):
                seen.append(kwargs)
                return {"object": "list", "data": [], "hasMore": False, "nextCursor": None}

        self.env["l10n_do_timbro.received_document"]._sync_company_page(self.company, client=FakeClient())
        self.assertIsNone(seen[0]["cursor"])
        self.assertEqual(
            self.company.timbro_received_sync_source_connection_id,
            self.company.timbro_source_connection_id,
        )

    def test_company_rule_hides_another_company_received_document(self):
        other = self.env["res.company"].create(
            {
                "name": "Otra empresa",
                "country_id": self.env.ref("base.do").id,
                "currency_id": self.env.ref("base.DOP").id,
                "vat": "101850043",
            }
        )
        model = self.env["l10n_do_timbro.received_document"]
        hidden = (
            model.sudo()
            .with_context(l10n_do_timbro_received_internal=True)
            .create(
                {
                    "company_id": other.id,
                    "source_connection_id": "60000000-0000-4000-8000-000000000006",
                    "fiscal_reception_id": "40000000-0000-4000-8000-000000000004",
                    "environment": "sandbox",
                    "fiscal_number": "E310000000124",
                    "document_type": "31",
                    "reception_state": "received",
                    "received_at": fields.Datetime.now(),
                    "issuer_tax_id": "101010101",
                    "buyer_tax_id": "101850043",
                    "response_status": "pending",
                }
            )
        )
        self.assertFalse(model.with_user(self.manager).search([("id", "=", hidden.id)]))

    def test_product_expense_account_is_resolved_in_received_company(self):
        other = self.env["res.company"].create(
            {
                "name": "Empresa de compras",
                "country_id": self.env.ref("base.do").id,
                "currency_id": self.env.ref("base.DOP").id,
                "vat": "123123124",
            }
        )
        supplier = self.env["res.partner"].create(
            {
                "name": "Proveedor compartido entre empresas",
                "vat": self.partner.vat,
                "supplier_rank": 1,
            }
        )
        other_expense = self.env["account.account"].create(
            {
                "name": "Gasto empresa de compras",
                "code": "699991",
                "account_type": "expense",
                "company_ids": [Command.set(other.ids)],
            }
        )
        product = self.env["product.product"].create(
            {
                "name": "Servicio multiempresa",
                "default_code": "MULTI-SERVICE",
            }
        )
        self._supplier_info(product, supplier, other, "MULTI-SERVICE")
        product.with_company(self.company).property_account_expense_id = self.expense
        product.with_company(other).property_account_expense_id = other_expense
        document = (
            self.env["l10n_do_timbro.received_document"]
            .sudo()
            .with_context(l10n_do_timbro_received_internal=True)
            .create(
                {
                    "company_id": other.id,
                    "source_connection_id": "80000000-0000-4000-8000-000000000008",
                    "fiscal_reception_id": "90000000-0000-4000-8000-000000000009",
                    "environment": "sandbox",
                    "fiscal_number": "E310000000125",
                    "document_type": "31",
                    "reception_state": "received",
                    "received_at": fields.Datetime.now(),
                    "issuer_tax_id": "101010101",
                    "buyer_tax_id": "123123124",
                    "response_status": "pending",
                    "hydration_state": "ready",
                    "issued_on": fields.Date.today(),
                    "currency_id": self.env.ref("base.DOP").id,
                    "partner_id": supplier.id,
                }
            )
        )
        line = (
            self.env["l10n_do_timbro.received_document_line"]
            .sudo()
            .with_context(l10n_do_timbro_received_internal=True)
            .create(
                {
                    "received_document_id": document.id,
                    "currency_id": self.env.ref("base.DOP").id,
                    "line_number": 1,
                    "item_code": "MULTI-SERVICE",
                    "item_codes": [{"type_code": "Interna", "code": "MULTI-SERVICE"}],
                    "item_name": "Servicio multiempresa",
                    "quantity_text": "1",
                    "quantity": 1,
                    "unit_price_text": "100",
                    "unit_price": 100,
                    "discount_text": "0",
                    "surcharge_text": "0",
                    "billing_indicator": "4",
                    "amount_text": "100",
                    "amount": 100,
                }
            )
        )
        line._auto_match()
        self.assertEqual(line.account_id, other_expense)
        self.assertEqual(line.product_id, product)

    def test_supplier_product_code_is_scoped_to_commercial_supplier_and_company(self):
        other_company = self.env["res.company"].create(
            {
                "name": "Segunda empresa de compras",
                "country_id": self.env.ref("base.do").id,
                "currency_id": self.env.ref("base.DOP").id,
                "vat": "101850043",
            }
        )
        supplier = self.env["res.partner"].create(
            {
                "name": "Proveedor comercial compartido",
                "vat": self.partner.vat,
                "supplier_rank": 1,
            }
        )
        other_vendor = self.env["res.partner"].create(
            {
                "name": "Otro proveedor",
                "supplier_rank": 1,
            }
        )
        child_contact = self.env["res.partner"].create(
            {
                "name": "Contacto de facturación del proveedor",
                "parent_id": supplier.id,
                "type": "invoice",
            }
        )
        company_product = self.env["product.product"].create({"name": "Producto proveedor empresa uno"})
        vendor_product = self.env["product.product"].create({"name": "Producto otro proveedor"})
        other_company_product = self.env["product.product"].create({"name": "Producto empresa dos"})
        code = "REUSED-VENDOR-SKU"
        self._supplier_info(company_product, supplier, self.company, code)
        self._supplier_info(vendor_product, other_vendor, self.company, code)
        self._supplier_info(other_company_product, supplier, other_company, code)

        company_line = self._received_line(
            self.company,
            child_contact,
            code,
            "E310000000126",
            item_codes=[{"type_code": "Interna", "code": code}],
        )
        other_company_line = self._received_line(
            other_company,
            supplier,
            code,
            "E310000000127",
            item_codes=[{"type_code": "Interna", "code": code}],
        )
        company_line._auto_match()
        other_company_line._auto_match()

        self.assertEqual(company_line.product_id, company_product)
        self.assertEqual(other_company_line.product_id, other_company_product)

    def test_retained_scalar_item_code_does_not_auto_match_but_manual_choice_survives(self):
        item_code = "LEGACY-SUPPLIER-SKU"
        product = self.env["product.product"].create(
            {"name": "Producto con referencia retenida", "default_code": item_code}
        )
        self._supplier_info(product, self.partner, self.company, item_code)
        line = self._received_line(
            self.company,
            self.partner,
            item_code,
            "E310000000128",
        )

        line._auto_match()

        self.assertFalse(line.product_id)
        self.assertEqual(line.item_code, item_code)
        self.assertFalse(line.item_codes)

        line.write({"product_id": product})
        line._auto_match()
        self.assertEqual(line.product_id, product)

    def test_multiple_typed_codes_select_only_one_unique_supplier_product(self):
        first = self.env["product.product"].create({"name": "Primer producto"})
        second = self.env["product.product"].create({"name": "Segundo producto"})
        self._supplier_info(first, self.partner, self.company, "SELLER-SKU-1")
        self._supplier_info(first, self.partner, self.company, "SELLER-EAN-1")
        self._supplier_info(second, self.partner, self.company, "SELLER-SKU-2")

        unique_line = self._received_line(
            self.company,
            self.partner,
            False,
            "E310000000130",
            item_codes=[
                {"type_code": "Interna", "code": "SELLER-SKU-1"},
                {"type_code": "EAN", "code": "SELLER-EAN-1"},
            ],
        )
        unique_line._auto_match()
        self.assertEqual(unique_line.product_id, first)

        ambiguous_line = self._received_line(
            self.company,
            self.partner,
            False,
            "E310000000131",
            item_codes=[
                {"type_code": "Interna", "code": "SELLER-SKU-1"},
                {"type_code": "PLU", "code": "SELLER-SKU-2"},
            ],
        )
        ambiguous_line._auto_match()
        self.assertFalse(ambiguous_line.product_id)
        ambiguous_line.write({"product_id": second})
        ambiguous_line._auto_match()
        self.assertEqual(ambiguous_line.product_id, second)

    def test_template_supplier_code_with_multiple_variants_stays_unmatched(self):
        attribute = self.env["product.attribute"].create({"name": "Color de artículo Timbro"})
        values = self.env["product.attribute.value"].create(
            [
                {"name": "Rojo", "attribute_id": attribute.id},
                {"name": "Azul", "attribute_id": attribute.id},
            ]
        )
        template = self.env["product.template"].create(
            {
                "name": "Artículo con variantes",
                "attribute_line_ids": [
                    Command.create(
                        {
                            "attribute_id": attribute.id,
                            "value_ids": [Command.set(values.ids)],
                        }
                    )
                ],
            }
        )
        self.env["product.supplierinfo"].create(
            {
                "partner_id": self.partner.id,
                "product_tmpl_id": template.id,
                "product_code": "AMBIGUOUS-VARIANT-SKU",
                "company_id": self.company.id,
            }
        )
        self.assertEqual(len(template.product_variant_ids), 2)
        line = self._received_line(
            self.company,
            self.partner,
            "AMBIGUOUS-VARIANT-SKU",
            "E310000000129",
            item_codes=[{"type_code": "Interna", "code": "AMBIGUOUS-VARIANT-SKU"}],
        )

        line._auto_match()

        self.assertFalse(line.product_id)

    def test_commercial_response_is_durable_and_separate_from_draft_bill(self):
        document, _client = self._sync_and_hydrate()
        document.with_user(self.manager).action_accept()
        outbox = document.response_outbox_id
        self.assertEqual(outbox.decision, "accepted")
        self.assertEqual(document.response_status, "pending")

        outbox.sudo().with_context(l10n_do_timbro_received_internal=True).write(
            {
                "state": "processing",
                "lease_token": "response-lease",
                "lease_until": fields.Datetime.now() + timedelta(minutes=5),
            }
        )
        outbox.flush_recordset()

        class FakeClient:
            @property
            def received_documents(inner_self):
                return inner_self

            def respond(inner_self, reception_id, response):
                self.assertEqual(response, {"decision": "accepted"})
                return self.summary(
                    response_status="accepted",
                    reception_id=document.fiscal_reception_id,
                )

        outbox._process_claimed(client=FakeClient())
        self.assertEqual(outbox.state, "succeeded")
        self.assertEqual(document.response_status, "accepted")
        with self.assertRaises(UserError):
            document.with_user(self.manager).action_reject()

    def test_unexpected_response_failure_is_retryable_without_losing_decision(self):
        document, _client = self._sync_and_hydrate()
        document.with_user(self.manager).action_accept()
        outbox = document.response_outbox_id
        outbox.sudo().with_context(l10n_do_timbro_received_internal=True).write(
            {
                "state": "processing",
                "lease_token": "response-lease",
                "lease_until": fields.Datetime.now() + timedelta(minutes=5),
            }
        )
        outbox.flush_recordset()

        class BrokenClient:
            @property
            def received_documents(inner_self):
                return inner_self

            def respond(inner_self, *args):
                raise RuntimeError("sensitive remote detail")

        with patch.object(received_response_model._logger, "exception"):
            outbox._process_claimed(client=BrokenClient())
        self.assertEqual(outbox.state, "retry")
        self.assertEqual(outbox.decision, "accepted")
        self.assertNotIn("sensitive remote detail", outbox.last_error_message)

    def test_sdk_failure_shows_spanish_copy_and_logs_the_english_detail(self):
        document, _client = self._sync_and_hydrate()
        document.with_user(self.manager).action_accept()
        outbox = document.response_outbox_id
        outbox.sudo().with_context(l10n_do_timbro_received_internal=True).write(
            {
                "state": "processing",
                "lease_token": "response-lease",
                "lease_until": fields.Datetime.now() + timedelta(minutes=5),
            }
        )
        outbox.flush_recordset()

        class RefusingClient:
            @property
            def received_documents(inner_self):
                return inner_self

            def respond(inner_self, *args):
                raise testing.api_error(
                    409, "response_already_recorded", request_id="req-response", message="Response already recorded"
                )

        with self.assertLogs(client_model._logger, level="WARNING") as logged:
            outbox._process_claimed(client=RefusingClient())
        self.assertEqual(outbox.state, "blocked")
        self.assertEqual(outbox.last_error_code, "response_already_recorded")
        self.assertEqual(
            outbox.last_error_message,
            "Timbro rechazó la solicitud (response_already_recorded). Revísala en Timbro antes de intentarlo "
            "otra vez; si se repite, escríbenos. Referencia para soporte: req-response.",
        )
        self.assertIn("Response already recorded", logged.output[0])

    def test_response_cannot_change_received_document_identity(self):
        document, _client = self._sync_and_hydrate()
        document.with_user(self.manager).action_accept()
        outbox = document.response_outbox_id
        outbox.sudo().with_context(l10n_do_timbro_received_internal=True).write(
            {
                "state": "processing",
                "lease_token": "response-identity-lease",
                "lease_until": fields.Datetime.now() + timedelta(minutes=5),
            }
        )
        outbox.flush_recordset()

        changed = self.summary(response_status="accepted")
        changed["eNcf"] = "E310000000999"

        class ConflictingClient:
            @property
            def received_documents(inner_self):
                return inner_self

            def respond(inner_self, *args):
                return changed

        outbox._process_claimed(client=ConflictingClient())
        document.invalidate_recordset()
        self.assertEqual(outbox.state, "blocked")
        self.assertEqual(outbox.last_error_code, "received_document_identity_conflict")
        self.assertEqual(document.fiscal_number, "E310000000123")
        self.assertEqual(document.response_status, "pending")

    def test_expired_hydration_lease_cannot_project(self):
        document, _client = self._sync_and_hydrate()
        document.sudo().with_context(l10n_do_timbro_received_internal=True).write(
            {
                "hydration_state": "processing",
                "hydration_resume_state": "artifact_pending",
                "lease_token": "expired-hydration-lease",
                "lease_until": fields.Datetime.now() - timedelta(seconds=1),
            }
        )
        document.flush_recordset()
        with self.assertRaises(LeaseLost):
            document._assert_lease("expired-hydration-lease")

    def test_rejection_motive_must_be_xml_safe(self):
        document, _client = self._sync_and_hydrate()
        document.response_motive_draft = "Control\x01invalido"
        with self.assertRaises(ValidationError):
            document.with_user(self.manager).action_reject()
        self.assertFalse(document.response_outbox_id)

    def test_source_replacement_quarantines_unsent_response(self):
        document, _client = self._sync_and_hydrate()
        document.with_user(self.manager).action_accept()
        old_source = document.source_connection_id
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_source_connection_id": "70000000-0000-4000-8000-000000000007",
            }
        )
        document.response_outbox_id.invalidate_recordset()
        self.assertEqual(document.source_connection_id, old_source)
        self.assertEqual(document.response_outbox_id.state, "blocked")
        self.assertEqual(
            document.response_outbox_id.last_error_code,
            "received_document_source_connection_changed",
        )

    def test_source_unit_must_map_before_bill_creation(self):
        document, _client = self._sync_and_hydrate()
        document.line_ids.sudo().with_context(l10n_do_timbro_received_internal=True).write(
            {
                "measurement_unit_code": "31",
            }
        )
        document.line_ids.with_user(self.manager).write(
            {
                "account_id": self.expense.id,
                "tax_ids": [Command.set(self.tax.ids)],
            }
        )
        self.assertEqual(document.line_ids.mapping_state, "needs_mapping")
        with self.assertRaises(ValidationError):
            document.with_user(self.manager).action_create_vendor_bill()

    def test_acquisition_and_export_profiles_do_not_become_ordinary_vendor_bills(self):
        document, _client = self._sync_and_hydrate()
        for document_type in ("41", "43", "46", "47"):
            document.sudo().with_context(l10n_do_timbro_received_internal=True).write(
                {
                    "document_type": document_type,
                }
            )
            with self.assertRaisesRegex(ValidationError, f"E{document_type}"):
                document.with_user(self.manager).action_create_vendor_bill()

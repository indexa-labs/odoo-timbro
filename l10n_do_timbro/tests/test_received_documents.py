# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import hashlib
from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from ..models import received_response as received_response_model
from ..models.client import TimbroReceivedDocumentArtifact
from ..models.outbox import LeaseLost


def signed_xml(fiscal_number="E310000000123"):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
    <ECF><Encabezado><IdDoc>
      <TipoeCF>31</TipoeCF><eNCF>{fiscal_number}</eNCF><IndicadorMontoGravado>0</IndicadorMontoGravado>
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
        cls.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "name": "INDEXA SRL",
            "vat": "131793916",
            "country_id": cls.env.ref("base.do").id,
            "currency_id": cls.env.ref("base.DOP").id,
            "timbro_origin": "https://timbro.example",
            "timbro_environment": "sandbox",
            "timbro_connection_state": "connected",
            "timbro_source_connection_id": "50000000-0000-4000-8000-000000000005",
        })
        cls.partner = cls.env["res.partner"].create({
            "name": "Proveedor Uno",
            "vat": "101010101",
            "supplier_rank": 1,
            "company_id": cls.company.id,
        })
        cls.expense = cls.env["account.account"].search([
            ("account_type", "in", ("expense", "expense_depreciation", "expense_direct_cost")),
            ("company_ids", "in", cls.company.ids),
        ], limit=1)
        cls.tax = cls.env["account.tax"].create({
            "name": "ITBIS compras 18 Timbro",
            "amount": 18,
            "amount_type": "percent",
            "type_tax_use": "purchase",
            "price_include": False,
            "company_id": cls.company.id,
            "timbro_tax_treatment": "itbis_18",
        })
        cls.manager = cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Responsable Timbro",
            "login": "responsable-timbro-recepcion",
            "company_id": cls.company.id,
            "company_ids": [Command.set(cls.company.ids)],
            "group_ids": [Command.set([
                cls.env.ref("account.group_account_user").id,
                cls.env.ref("l10n_do_timbro.group_timbro_manager").id,
            ])],
        })

    @classmethod
    def summary(cls, *, response_status="pending"):
        return {
            "fiscal_reception_id": "10000000-0000-4000-8000-000000000001",
            "environment": "sandbox",
            "e_ncf": "E310000000123",
            "state": "received",
            "rnc_emisor": "101010101",
            "rnc_comprador": "131793916",
            "received_at": "2026-09-10T12:13:15Z",
            "commercial_response": {
                "status": response_status,
                "submission_state": "submitted" if response_status != "pending" else None,
                "recorded_at": "2026-09-10T12:15:00Z" if response_status != "pending" else None,
                "motive": None,
            },
        }

    def _sync_and_hydrate(self):
        summary = self.summary()

        class FakeClient:
            def list_received_documents(inner_self, **kwargs):
                return {"object": "list", "data": [summary], "has_more": False, "next_cursor": None}

            def get_received_document(inner_self, reception_id):
                return {"summary": summary, "not_received_reason": None, "received_xml_sha256": digest}

            def received_document_artifact(inner_self, reception_id):
                return TimbroReceivedDocumentArtifact(xml, "application/xml", digest, len(xml))

        xml = signed_xml()
        digest = hashlib.sha256(xml).hexdigest()
        model = self.env["l10n_do_timbro.received_document"]
        self.assertEqual(model._sync_company_page(self.company, client=FakeClient()), 1)
        document = model.search([("company_id", "=", self.company.id)])
        self.assertEqual(document.partner_id, self.partner)
        document.sudo().with_context(l10n_do_timbro_received_internal=True).write({
            "hydration_state": "processing",
            "hydration_resume_state": "metadata_pending",
            "lease_token": "metadata-lease",
            "lease_until": fields.Datetime.now() + timedelta(minutes=5),
        })
        document.flush_recordset()
        document._hydrate_claimed(client=FakeClient())
        self.assertEqual(document.hydration_state, "artifact_pending")
        document.sudo().with_context(l10n_do_timbro_received_internal=True).write({
            "hydration_state": "processing",
            "hydration_resume_state": "artifact_pending",
            "lease_token": "artifact-lease",
            "lease_until": fields.Datetime.now() + timedelta(minutes=5),
        })
        document.flush_recordset()
        document._hydrate_claimed(client=FakeClient())
        self.assertEqual(document.hydration_state, "ready")
        return document, FakeClient()

    def test_repeated_delivery_creates_one_inbox_entry_artifact_and_bill(self):
        document, client = self._sync_and_hydrate()
        model = self.env["l10n_do_timbro.received_document"]
        model._sync_company_page(self.company, client=client)
        self.assertEqual(model.search_count([("company_id", "=", self.company.id)]), 1)
        self.assertEqual(len(document.line_ids), 1)
        self.assertTrue(document.xml_attachment_id)

        document.line_ids.with_user(self.manager).write({
            "account_id": self.expense.id,
            "tax_ids": [Command.set(self.tax.ids)],
        })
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

    def test_source_facts_are_rpc_immutable_but_mapping_remains_editable(self):
        document, _client = self._sync_and_hydrate()
        with self.assertRaises(AccessError):
            document.with_user(self.manager).write({"fiscal_number": "E310000000999"})
        with self.assertRaises(AccessError):
            document.line_ids.with_user(self.manager).write({"amount_text": "1.00"})
        document.with_user(self.manager).write({"partner_id": self.partner.id})

    def test_sync_cursor_is_bound_to_source_connection_and_environment(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "timbro_source_connection_id": "20000000-0000-4000-8000-000000000002",
            "timbro_received_sync_source_connection_id": "30000000-0000-4000-8000-000000000003",
            "timbro_received_sync_environment": "sandbox",
            "timbro_received_sync_cursor": "cursor-from-old-connection",
        })
        seen = []

        class FakeClient:
            def list_received_documents(inner_self, **kwargs):
                seen.append(kwargs)
                return {"object": "list", "data": [], "has_more": False, "next_cursor": None}

        self.env["l10n_do_timbro.received_document"]._sync_company_page(
            self.company, client=FakeClient()
        )
        self.assertIsNone(seen[0]["cursor"])
        self.assertEqual(
            self.company.timbro_received_sync_source_connection_id,
            self.company.timbro_source_connection_id,
        )

    def test_company_rule_hides_another_company_received_document(self):
        other = self.env["res.company"].create({
            "name": "Otra empresa",
            "country_id": self.env.ref("base.do").id,
            "currency_id": self.env.ref("base.DOP").id,
            "vat": "123123123",
        })
        model = self.env["l10n_do_timbro.received_document"]
        hidden = model.sudo().with_context(l10n_do_timbro_received_internal=True).create({
            "company_id": other.id,
            "source_connection_id": "60000000-0000-4000-8000-000000000006",
            "fiscal_reception_id": "40000000-0000-4000-8000-000000000004",
            "environment": "sandbox",
            "fiscal_number": "E310000000124",
            "document_type": "31",
            "reception_state": "received",
            "received_at": fields.Datetime.now(),
            "issuer_tax_id": "101010101",
            "buyer_tax_id": "123123123",
            "response_status": "pending",
        })
        self.assertFalse(model.with_user(self.manager).search([("id", "=", hidden.id)]))

    def test_product_expense_account_is_resolved_in_received_company(self):
        other = self.env["res.company"].create({
            "name": "Empresa de compras",
            "country_id": self.env.ref("base.do").id,
            "currency_id": self.env.ref("base.DOP").id,
            "vat": "123123124",
        })
        other_expense = self.env["account.account"].create({
            "name": "Gasto empresa de compras",
            "code": "699991",
            "account_type": "expense",
            "company_ids": [Command.set(other.ids)],
        })
        product = self.env["product.product"].create({
            "name": "Servicio multiempresa",
            "default_code": "MULTI-SERVICE",
        })
        product.with_company(self.company).property_account_expense_id = self.expense
        product.with_company(other).property_account_expense_id = other_expense
        document = self.env["l10n_do_timbro.received_document"].sudo().with_context(
            l10n_do_timbro_received_internal=True
        ).create({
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
            "currency_id": self.env.ref("base.DOP").id,
        })
        line = self.env["l10n_do_timbro.received_document_line"].sudo().with_context(
            l10n_do_timbro_received_internal=True
        ).create({
            "received_document_id": document.id,
            "currency_id": self.env.ref("base.DOP").id,
            "line_number": 1,
            "item_code": "MULTI-SERVICE",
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
        })
        line._auto_match()
        self.assertEqual(line.account_id, other_expense)
        self.assertEqual(line.product_id, product)

    def test_commercial_response_is_durable_and_separate_from_draft_bill(self):
        document, _client = self._sync_and_hydrate()
        document.with_user(self.manager).action_accept()
        outbox = document.response_outbox_id
        self.assertEqual(outbox.decision, "accepted")
        self.assertEqual(document.response_status, "pending")

        outbox.sudo().with_context(l10n_do_timbro_received_internal=True).write({
            "state": "processing",
            "lease_token": "response-lease",
            "lease_until": fields.Datetime.now() + timedelta(minutes=5),
        })
        outbox.flush_recordset()

        class FakeClient:
            def respond_to_received_document(inner_self, reception_id, decision, motive):
                self.assertEqual(decision, "accepted")
                self.assertIsNone(motive)
                return {"summary": self.summary(response_status="accepted")}

        outbox._process_claimed(client=FakeClient())
        self.assertEqual(outbox.state, "succeeded")
        self.assertEqual(document.response_status, "accepted")
        with self.assertRaises(UserError):
            document.with_user(self.manager).action_reject()

    def test_unexpected_response_failure_is_retryable_without_losing_decision(self):
        document, _client = self._sync_and_hydrate()
        document.with_user(self.manager).action_accept()
        outbox = document.response_outbox_id
        outbox.sudo().with_context(l10n_do_timbro_received_internal=True).write({
            "state": "processing",
            "lease_token": "response-lease",
            "lease_until": fields.Datetime.now() + timedelta(minutes=5),
        })
        outbox.flush_recordset()

        class BrokenClient:
            def respond_to_received_document(inner_self, *args):
                raise RuntimeError("sensitive remote detail")

        with patch.object(received_response_model._logger, "exception"):
            outbox._process_claimed(client=BrokenClient())
        self.assertEqual(outbox.state, "retry")
        self.assertEqual(outbox.decision, "accepted")
        self.assertNotIn("sensitive remote detail", outbox.last_error_message)

    def test_response_cannot_change_received_document_identity(self):
        document, _client = self._sync_and_hydrate()
        document.with_user(self.manager).action_accept()
        outbox = document.response_outbox_id
        outbox.sudo().with_context(l10n_do_timbro_received_internal=True).write({
            "state": "processing",
            "lease_token": "response-identity-lease",
            "lease_until": fields.Datetime.now() + timedelta(minutes=5),
        })
        outbox.flush_recordset()

        changed = self.summary(response_status="accepted")
        changed["e_ncf"] = "E310000000999"

        class ConflictingClient:
            def respond_to_received_document(inner_self, *args):
                return {"summary": changed}

        outbox._process_claimed(client=ConflictingClient())
        document.invalidate_recordset()
        self.assertEqual(outbox.state, "blocked")
        self.assertEqual(outbox.last_error_code, "received_document_identity_conflict")
        self.assertEqual(document.fiscal_number, "E310000000123")
        self.assertEqual(document.response_status, "pending")

    def test_expired_hydration_lease_cannot_project(self):
        document, _client = self._sync_and_hydrate()
        document.sudo().with_context(l10n_do_timbro_received_internal=True).write({
            "hydration_state": "processing",
            "hydration_resume_state": "artifact_pending",
            "lease_token": "expired-hydration-lease",
            "lease_until": fields.Datetime.now() - timedelta(seconds=1),
        })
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
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
            "timbro_source_connection_id": "70000000-0000-4000-8000-000000000007",
        })
        document.response_outbox_id.invalidate_recordset()
        self.assertEqual(document.source_connection_id, old_source)
        self.assertEqual(document.response_outbox_id.state, "blocked")
        self.assertEqual(
            document.response_outbox_id.last_error_code,
            "received_document_source_connection_changed",
        )

    def test_source_unit_must_map_before_bill_creation(self):
        document, _client = self._sync_and_hydrate()
        document.line_ids.sudo().with_context(l10n_do_timbro_received_internal=True).write({
            "measurement_unit_code": "31",
        })
        document.line_ids.with_user(self.manager).write({
            "account_id": self.expense.id,
            "tax_ids": [Command.set(self.tax.ids)],
        })
        self.assertEqual(document.line_ids.mapping_state, "needs_mapping")
        with self.assertRaises(ValidationError):
            document.with_user(self.manager).action_create_vendor_bill()

    def test_acquisition_and_export_profiles_do_not_become_ordinary_vendor_bills(self):
        document, _client = self._sync_and_hydrate()
        for document_type in ("41", "43", "46", "47"):
            document.sudo().with_context(l10n_do_timbro_received_internal=True).write({
                "document_type": document_type,
            })
            with self.assertRaisesRegex(ValidationError, f"E{document_type}"):
                document.with_user(self.manager).action_create_vendor_bill()

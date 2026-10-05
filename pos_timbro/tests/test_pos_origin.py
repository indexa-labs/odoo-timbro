# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import hashlib
import json
from copy import deepcopy
from unittest.mock import patch

from odoo import Command, fields
from odoo.addons.l10n_do_timbro.tests.common import connect_timbro
from odoo.addons.point_of_sale.tests.common import CommonPosTest
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import tagged
from timbro_invoices import testing

from .payments import set_payments_key


def invoice_projection(row, invoice_id, status, fiscal_number, xml=None, pdf=None, accepted_at=None):
    request = json.loads(row.payload_json)
    return {
        "id": invoice_id,
        "invoiceReference": request["invoiceReference"],
        "type": request["type"],
        "environment": "sandbox",
        "source": {**request["source"], "contentSha256": "d" * 64},
        "status": status,
        "fiscalIdentity": {"type": request["type"], "eNcf": fiscal_number},
        "acceptedAt": accepted_at,
        "files": {
            "xml": xml or {"status": "notApplicable"},
            "pdf": pdf or {"status": "notApplicable"},
        },
        "diagnostics": [],
    }


@tagged("post_install", "-at_install")
class PosFiscalOriginTests(CommonPosTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company.country_id = cls.env.ref("base.do")
        cls.company.account_fiscal_country_id = cls.env.ref("base.do")
        cls.currency = cls.env.ref("base.DOP")
        cls.currency.active = True
        cls.company.currency_id = cls.currency
        set_payments_key(cls.company)
        tax_group = cls.env["account.tax.group"].search(
            [
                ("company_id", "=", cls.company.id),
                ("country_id", "=", cls.company.country_id.id),
            ],
            limit=1,
        )
        if not tax_group:
            tax_group = cls.env["account.tax.group"].create(
                {
                    "name": "POS source ITBIS",
                    "company_id": cls.company.id,
                    "country_id": cls.company.country_id.id,
                }
            )
        cls.tax_account = cls.company_data["default_account_tax_sale"]
        tax_repartition_lines = [
            Command.create({"repartition_type": "base"}),
            Command.create(
                {
                    "repartition_type": "tax",
                    "account_id": cls.tax_account.id,
                }
            ),
        ]
        cls.tax = cls.env["account.tax"].create(
            {
                "name": "POS source ITBIS 18",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": cls.company.id,
                "tax_group_id": tax_group.id,
                "l10n_do_fiscal_tax_treatment": "itbis_18",
                "invoice_repartition_line_ids": tax_repartition_lines,
                "refund_repartition_line_ids": tax_repartition_lines,
            }
        )
        cls.anonymous = cls.env["res.partner"].create(
            {
                "name": "POS final consumer",
                "company_id": cls.company.id,
            }
        )
        cls.company.timbro_final_consumer_partner_id = cls.anonymous
        cls.pricelist = cls.env["product.pricelist"].create(
            {
                "name": "POS source DOP",
                "currency_id": cls.currency.id,
            }
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "POS source product",
                "is_storable": True,
                "available_in_pos": True,
                "list_price": 100,
                "standard_price": 10,
                "company_id": cls.company.id,
                "taxes_id": [(6, 0, cls.tax.ids)],
            }
        )
        cls.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "vat": "131793916",
                "phone": "809-555-0100",
                "email": "pos-source@example.com",
                "website": "https://pos-source.example",
            }
        )
        connect_timbro(cls.company, timbro_fiscal_readiness_state="ready")
        cls.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(
            l10n_do_timbro_readiness_internal=True,
        ).create(
            {
                "company_id": cls.company.id,
                "document_type": "32",
                "status": "ready",
            }
        )
        cash_journal = cls.company_data["default_journal_cash"].copy(
            default={
                "name": "POS source cash",
                "code": "PSRC",
            }
        )
        cls.cash_method = cls.cash_payment_method.copy(
            default={
                "name": "POS source cash",
                "journal_id": cash_journal.id,
            }
        )
        cls.config = cls.env["pos.config"].create(
            {
                "name": "POS fiscal source",
                "company_id": cls.company.id,
                "payment_method_ids": [(6, 0, cls.cash_method.ids)],
                "use_pricelist": True,
                "available_pricelist_ids": [(6, 0, cls.pricelist.ids)],
                "pricelist_id": cls.pricelist.id,
                "l10n_do_pos_fiscal_family": "e",
            }
        )

    def _open_session(self):
        self.config.open_ui()
        session = self.config.current_session_id
        session.set_opening_control(0, None)
        self.assertEqual(session.state, "opened")
        return session

    def _ui_order_data(self, uuid, *, to_invoice=False):
        price_unit = self.pricelist._get_product_price(self.product, 1)
        tax_values = self.tax.compute_all(
            price_unit,
            self.currency,
            1,
            product=self.product,
            partner=self.anonymous,
        )
        line = (
            0,
            0,
            {
                "id": 1,
                "price_unit": price_unit,
                "product_id": self.product.id,
                "price_subtotal": tax_values["total_excluded"],
                "price_subtotal_incl": tax_values["total_included"],
                "qty": 1,
                "tax_ids": [(6, 0, self.tax.ids)],
            },
        )
        payment = (
            0,
            0,
            {
                "amount": tax_values["total_included"],
                "name": fields.Datetime.to_string(fields.Datetime.now()),
                "payment_method_id": self.cash_method.id,
            },
        )
        return {
            "amount_paid": tax_values["total_included"],
            "amount_return": 0,
            "amount_tax": tax_values["total_included"] - tax_values["total_excluded"],
            "amount_total": tax_values["total_included"],
            "date_order": fields.Datetime.to_string(fields.Datetime.now()),
            "fiscal_position_id": self.config.default_fiscal_position_id.id,
            "pricelist_id": self.config.pricelist_id.id,
            "name": f"Order {uuid}",
            "lines": [line],
            "partner_id": False,
            "session_id": self.pos_session.id,
            "payment_ids": [payment],
            "uuid": uuid,
            "user_id": self.env.uid,
            "to_invoice": to_invoice,
            "timbro_document_code": "32",
        }

    def test_paid_e32_pos_order_is_its_own_immutable_fiscal_source(self):
        session = self._open_session()
        self.pos_session = session
        self.currency = session.currency_id
        self.pricelist = self.config.pricelist_id
        order_data = self._ui_order_data("pos-origin-e32-0001")

        first = self.env["pos.order"].sync_from_ui([deepcopy(order_data)])
        order = self.env["pos.order"].browse(first["pos.order"][0]["id"])
        self.assertEqual(order.state, "paid")
        self.assertFalse(order.to_invoice)
        self.assertFalse(order.account_move)
        self.assertEqual(order.amount_total, 118)
        self.assertEqual(order.amount_tax, 18)
        self.assertEqual(order.l10n_do_fiscal_income_type, "01")
        self.company.l10n_do_fiscal_default_income_type = "04"
        self.assertEqual(order._timbro_pos_snapshot()["income_type"], "01")
        with self.assertRaises(UserError):
            order.l10n_do_fiscal_income_type = "04"
        self.assertFalse(order.timbro_receipt_fiscal_number)

        Outbox = self.env["l10n_do_timbro.outbox"].sudo()
        outbox = Outbox.search([("company_id", "=", order.company_id.id), ("pos_order_id", "=", order.id)])
        self.assertEqual(len(outbox), 1)
        self.assertFalse(outbox.move_id)
        self.assertEqual(outbox.pos_order_id, order)
        payload = json.loads(outbox.payload_json)
        self.assertEqual(
            outbox.payload_json,
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        )
        self.assertEqual(payload["currency"], "DOP")
        self.assertEqual(payload["items"][0]["unitPrice"], "100.0000")
        self.assertEqual(
            payload["paymentTerms"]["allocations"],
            [{"method": "cash", "amount": "118.00"}],
        )
        source = order._timbro_pos_snapshot()
        self.assertEqual(source["amount_untaxed"], 100)
        self.assertEqual(source["amount_tax"], 18)
        self.assertEqual(source["amount_total"], 118)

        payment_count = self.env["pos.payment"].search_count([("pos_order_id", "=", order.id)])
        second = self.env["pos.order"].sync_from_ui([deepcopy(order_data)])
        order.invalidate_recordset()
        self.assertEqual(second["pos.order"][0]["id"], order.id)
        self.assertFalse(order.account_move)
        self.assertEqual(self.env["pos.payment"].search_count([("pos_order_id", "=", order.id)]), payment_count)
        self.assertEqual(Outbox.search_count([("pos_order_id", "=", order.id)]), 1)

        changed_request = order._timbro_pos_issue_request()
        changed_request["items"][0]["unitPrice"] = "119.0000"
        with self.assertRaises(UserError):
            Outbox._create_from_pos_order(order, changed_request)

        other_company = self.env["res.company"].create({"name": "Other POS fiscal company"})
        other_user = (
            self.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Other POS cashier",
                    "login": "other-pos-fiscal-cashier",
                    "company_id": other_company.id,
                    "company_ids": [(6, 0, other_company.ids)],
                    "group_ids": [(6, 0, self.env.ref("point_of_sale.group_pos_user").ids)],
                }
            )
        )
        with self.assertRaises(AccessError):
            Outbox._create_from_pos_order(order.with_user(other_user), order._timbro_pos_issue_request())

        restricted_user = (
            self.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Restricted POS invoice user",
                    "login": "restricted-pos-invoice-user",
                    "company_id": self.company.id,
                    "company_ids": [(6, 0, self.company.ids)],
                    "group_ids": [(6, 0, self.env.ref("base.group_user").ids)],
                }
            )
        )
        invoice_values = order._prepare_invoice_vals()
        with self.assertRaises(AccessError):
            self.env["account.move"].with_user(restricted_user).sudo().with_context(
                linked_to_pos=True,
            ).create(invoice_values)
        with self.assertRaises(ValidationError):
            self.env["account.move"].sudo().with_context(linked_to_pos=True).create(
                {
                    **invoice_values,
                    "company_id": other_company.id,
                }
            )

        cashier = (
            self.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "POS fiscal cashier",
                    "login": "pos-fiscal-late-invoice-cashier",
                    "company_id": self.company.id,
                    "company_ids": [(6, 0, self.company.ids)],
                    "group_ids": [(6, 0, self.env.ref("point_of_sale.group_pos_user").ids)],
                }
            )
        )
        self.assertEqual(self.config.journal_id.code, "POSS")
        self.assertEqual(self.config.closing_journal_id.code, "POSC")

        session.config_id.closing_journal_id.l10n_latam_use_documents = True
        self.assertTrue(session.config_id.closing_journal_id.l10n_latam_use_documents)
        cashier_session = session.with_user(cashier)
        closing_data = cashier_session.get_closing_control_data()
        cash_method = self.config._get_cash_payment_method()
        cashier_session.close_session_from_ui(
            {
                cash_method.id: closing_data["default_cash_details"]["payment_amount"],
            }
        )
        self.assertEqual(session.state, "closed")
        related_moves = session._get_related_account_moves()
        self.assertTrue(related_moves)
        for move in related_moves:
            self.assertEqual(move.state, "posted")
            self.assertAlmostEqual(sum(move.line_ids.mapped("balance")), 0, places=2)
        income_balance = sum(
            line.balance
            for line in related_moves.line_ids
            if line.account_id.account_type in ("income", "income_other")
        )
        self.assertAlmostEqual(income_balance, -100, places=2)
        tax_balance = sum(line.balance for line in related_moves.line_ids if line.account_id == self.tax_account)
        self.assertAlmostEqual(tax_balance, -18, places=2)
        settlement_balance = sum(
            line.balance
            for line in related_moves.line_ids
            if line.account_id == cash_method.journal_id.default_account_id
        )
        self.assertAlmostEqual(settlement_balance, 118, places=2)
        global_move = order.account_move
        self.assertEqual(global_move.move_type, "out_invoice")
        self.assertEqual(global_move.pos_session_sales_id, session)
        self.assertFalse(global_move.pos_session_refunds_id)
        self.assertFalse(global_move.l10n_latam_use_documents)
        self.assertFalse(global_move.l10n_latam_document_type_id)
        self.assertFalse(global_move._timbro_is_supported_document())
        self.assertEqual(global_move._l10n_do_get_ncf(), "")
        Move = self.env["account.move"]
        self.assertNotIn(global_move, Move.search([("l10n_latam_use_documents", "=", True)]))
        self.assertNotIn(global_move, Move.search([("l10n_latam_use_documents", "!=", False)]))
        self.assertIn(global_move, Move.search([("l10n_latam_use_documents", "=", False)]))
        self.assertIn(global_move, Move.search([("l10n_latam_use_documents", "!=", True)]))
        self.assertEqual(Outbox.search_count([("move_id", "=", global_move.id)]), 0)
        self.assertFalse(order.is_singly_invoiced)
        self.assertIn(order.account_move, session.move_ids)
        self.assertTrue(order.is_globally_invoiced)
        order.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_operation_status": "outcome_unknown",
                "timbro_fiscal_number": "E320000000987",
            }
        )
        order.invalidate_recordset()
        self.assertEqual(order.timbro_fiscal_state, "fiscal_unknown")
        self.assertFalse(order.timbro_receipt_fiscal_number)
        self.assertEqual(order._timbro_pos_issue_request(), json.loads(outbox.payload_json))
        callbacks = self.env["pos_timbro.fiscal_reference_outbox"].sudo()
        callback_count_before_projection = callbacks.search_count(
            [
                ("pos_order_id", "=", order.id),
            ]
        )
        self.assertEqual(callback_count_before_projection, 0)
        signed_xml = b"<signed/>"
        signed_sha256 = hashlib.sha256(signed_xml).hexdigest()
        projection = invoice_projection(
            outbox,
            "pos-source-accepted",
            "accepted",
            "E320000000987",
            xml={
                "status": "ready",
                "sha256": signed_sha256,
                "byteLength": len(signed_xml),
                "mediaType": "application/xml",
            },
            pdf={"status": "pending", "stage": "rendering"},
            accepted_at="2026-09-29T12:30:00Z",
        )
        outbox.with_context(timbro_internal_outbox=True).write(
            {
                "state": "processing",
                "lease_token": projection["id"],
            }
        )

        class AcceptedProjectionClient:
            invoices = property(lambda client: client)

            def issue(self, _request):
                return projection

            create = issue

            def find_invoice(self, _invoice_reference):
                return None

            def download_xml(self, returned_operation_id):

                return self.download(returned_operation_id, "xml")

            def download_pdf(self, returned_operation_id):

                return self.download(returned_operation_id, "pdf")

            def download(self, returned_operation_id, kind):
                self_outer.assertEqual(returned_operation_id, projection["id"])
                self_outer.assertEqual(kind, "xml")
                return testing.invoice_xml_download(
                    signed_xml, invoice_id=returned_operation_id, file_sha256=signed_sha256
                )

        self_outer = self

        with patch.object(type(outbox), "_client", return_value=AcceptedProjectionClient()):
            outbox._process_claimed()
        outbox.invalidate_recordset()
        self.assertEqual(order.timbro_fiscal_state, "fiscal_issued")
        self.assertEqual(order.timbro_receipt_fiscal_number, "E320000000987")
        self.assertEqual(outbox.operation_id, projection["id"])
        self.assertEqual(order.timbro_operation_id, outbox.operation_id)
        self.assertFalse(global_move.timbro_operation_id)
        self.assertEqual(Outbox.search_count([("pos_order_id", "=", order.id)]), 1)
        self.assertEqual(
            callbacks.search_count([("pos_order_id", "=", order.id)]),
            callback_count_before_projection,
        )

        cashier_order = order.with_user(cashier)
        self.assertIn(global_move.id, cashier_session.sale_move_ids.ids)
        with self.assertRaises(AccessError):
            cashier_session._create_partial_reversal_move_from_session_closing(cashier_order)
        with self.assertRaises(AccessError):
            session.with_user(other_user)._create_partial_reversal_move_from_session_closing(
                order.with_user(other_user),
            )
        self.assertFalse(Move.search_count([("reversed_pos_order_id", "=", order.id)]))

        action = cashier_order.action_pos_order_invoice()
        cashier_order.invalidate_recordset()
        self.assertNotIn(global_move.id, cashier_session.sale_move_ids.ids)
        invoice = Move.browse(action["res_id"])
        self.assertEqual(order.account_move, invoice)
        self.assertEqual(invoice.timbro_pos_fiscal_origin_id, order)
        self.assertEqual(invoice.l10n_do_fiscal_income_type, order.l10n_do_fiscal_income_type)
        self.assertTrue(order.is_singly_invoiced)
        self.assertFalse(order.is_globally_invoiced)
        self.assertEqual(invoice.move_type, "out_invoice")
        self.assertFalse(invoice.l10n_latam_use_documents)
        self.assertFalse(invoice.l10n_latam_document_type_id)
        self.assertAlmostEqual(invoice.amount_untaxed, 100, places=2)
        self.assertAlmostEqual(invoice.amount_tax, 18, places=2)
        self.assertAlmostEqual(invoice.amount_total, 118, places=2)
        self.assertEqual(invoice._l10n_do_get_ncf(), order.timbro_fiscal_number)
        self.assertEqual(cashier_order.account_move, invoice)
        self.assertEqual(order.timbro_receipt_fiscal_number, "E320000000987")
        self.assertFalse(invoice.timbro_fiscal_number)
        self.assertFalse(invoice.timbro_operation_id)
        reversal = order.reversed_move_ids.ensure_one()
        self.assertEqual(reversal.move_type, "entry")
        self.assertEqual(reversal.reversed_pos_order_id, order)
        self.assertFalse(reversal.l10n_latam_use_documents)
        self.assertFalse(reversal.l10n_latam_document_type_id)
        self.assertFalse(reversal._timbro_is_supported_document())
        self.assertFalse(reversal.timbro_operation_id)
        self.assertNotIn(reversal, Move.search([("l10n_latam_use_documents", "=", True)]))
        self.assertNotIn(reversal, Move.search([("l10n_latam_use_documents", "!=", False)]))
        self.assertIn(reversal, Move.search([("l10n_latam_use_documents", "=", False)]))
        self.assertIn(reversal, Move.search([("l10n_latam_use_documents", "!=", True)]))
        self.assertEqual(Outbox.search_count([("pos_order_id", "=", order.id)]), 1)
        self.assertEqual(Outbox.search_count([("move_id", "=", invoice.id)]), 0)
        self.assertEqual(Outbox.search_count([("move_id", "=", reversal.id)]), 0)
        self.assertEqual(
            callbacks.search_count([("pos_order_id", "=", order.id)]),
            callback_count_before_projection,
        )
        with self.assertRaises(AccessError):
            invoice.write({"timbro_pos_fiscal_origin_id": False})
        with self.assertRaises(ValidationError):
            self.env["account.move"].sudo().with_context(linked_to_pos=True).create(invoice_values)

        final_moves = session._get_related_account_moves() | invoice
        final_income = sum(
            line.balance for line in final_moves.line_ids if line.account_id.account_type in ("income", "income_other")
        )
        final_tax = sum(line.balance for line in final_moves.line_ids if line.account_id == self.tax_account)
        final_settlement = sum(
            line.balance
            for line in final_moves.line_ids
            if line.account_id == cash_method.journal_id.default_account_id
        )
        self.assertAlmostEqual(final_income, -100, places=2)
        self.assertAlmostEqual(final_tax, -18, places=2)
        self.assertAlmostEqual(final_settlement, 118, places=2)

        retained = outbox.read(["source_id", "source_version", "operation_id", "payload_json", "attempt_count"])[0]
        invoice.action_timbro_check_status()
        self.assertEqual(outbox.read(list(retained))[0], retained)
        self.assertEqual(Outbox.search_count([("pos_order_id", "=", order.id)]), 1)
        self.assertFalse(Outbox.search_count([("move_id", "=", invoice.id)]))

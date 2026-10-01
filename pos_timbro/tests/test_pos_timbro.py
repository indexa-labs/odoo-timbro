"""Community Odoo 20 POS and invoice handoff coverage."""

import importlib.util
import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from odoo import fields
from odoo.addons.l10n_do_timbro.models.client import TimbroResponse
from odoo.addons.l10n_do_timbro.tests.common import connect_timbro
from odoo.addons.point_of_sale.tests.common import CommonPosTest
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.orm.models import get_public_method
from odoo.tests.common import tagged
from psycopg2 import IntegrityError

from ..models.checkout_client import TimbroPaymentsClient


@tagged("post_install", "-at_install")
class PosTimbroTests(CommonPosTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company.country_id = cls.env.ref("base.do")
        cls.company.account_fiscal_country_id = cls.env.ref("base.do")
        cls.dop = cls.env.ref("base.DOP")
        cls.dop.active = True
        cls.company.currency_id = cls.dop
        cls.sale_journal = cls.env["account.journal"].search(
            [("type", "=", "sale"), ("company_id", "=", cls.company.id)], limit=1
        )
        cls.tax_group = cls.env["account.tax.group"].search(
            [
                ("company_id", "=", cls.company.id),
                ("country_id", "=", cls.company.country_id.id),
            ],
            limit=1,
        )
        if not cls.tax_group:
            cls.tax_group = cls.env["account.tax.group"].create(
                {
                    "name": "POS Timbro ITBIS",
                    "company_id": cls.company.id,
                    "country_id": cls.company.country_id.id,
                }
            )
        cls.tax = cls.env["account.tax"].create(
            {
                "name": "POS Timbro ITBIS 18",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": cls.company.id,
                "tax_group_id": cls.tax_group.id,
                "timbro_tax_treatment": "itbis_18",
            }
        )
        cls.anonymous = cls.env["res.partner"].create(
            {
                "name": "Consumidor POS sin RNC",
                "company_id": cls.company.id,
            }
        )
        cls.company.timbro_final_consumer_partner_id = cls.anonymous
        cls.pricelist = cls.env["product.pricelist"].create(
            {
                "name": "Timbro POS DOP",
                "currency_id": cls.dop.id,
            }
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Timbro POS good",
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
                "email": "pos@example.com",
                "website": "https://pos.example",
            }
        )
        connect_timbro(cls.company, timbro_fiscal_readiness_state="ready")
        cls.e2e_cash_journal = cls.company_data["default_journal_cash"].copy(
            default={
                "name": "Timbro POS Cash",
                "code": "TCSH",
            }
        )
        cls.e2e_cash_payment_method = cls.cash_payment_method.copy(
            default={
                "name": "Timbro POS Cash",
                "journal_id": cls.e2e_cash_journal.id,
            }
        )
        cls.config = cls.env["pos.config"].create(
            {
                "name": "Timbro POS end-to-end",
                "company_id": cls.company.id,
                "journal_id": cls.sale_journal.id,
                "payment_method_ids": [(6, 0, cls.e2e_cash_payment_method.ids)],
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

    def _enable_checkout(self):
        checkout_method = self.bank_payment_method.copy(
            default={
                "name": "Timbro Checkout",
                "timbro_checkout_dedicated": True,
            }
        )
        self.config.write(
            {
                "payment_method_ids": [(4, checkout_method.id)],
                "checkout_enabled": True,
                "checkout_api_origin": "https://api.timbro.example",
                "checkout_merchant_account_id": "merchant_account_test",
                "checkout_api_credential_env": "TIMBRO_ODOO_TEST_CREDENTIAL",
                "checkout_environment": "test",
                "checkout_payment_method_id": checkout_method.id,
                "checkout_allow_tips": False,
            }
        )
        return checkout_method

    def _draft_checkout_order(self, *, taxes=None, discount=0, price_unit=100, qty=1):
        self._enable_checkout()
        readiness = (
            self.env["l10n_do_timbro.numbering_readiness"]
            .sudo()
            .with_context(
                l10n_do_timbro_readiness_internal=True,
            )
        )
        if not readiness.search([("company_id", "=", self.company.id), ("document_type", "=", "32")]):
            readiness.create({"company_id": self.company.id, "document_type": "32", "status": "ready"})
        session = self._open_session()
        taxes = taxes or self.tax
        discounted_unit = price_unit * (1 - discount / 100)
        computed = taxes.compute_all(
            discounted_unit,
            self.dop,
            qty,
            product=self.product,
            partner=self.anonymous,
        )
        order = self.env["pos.order"].create(
            {
                "name": "Checkout draft",
                "session_id": session.id,
                "company_id": self.company.id,
                "pricelist_id": self.pricelist.id,
                "partner_id": self.anonymous.id,
                "fiscal_position_id": self.config.default_fiscal_position_id.id,
                "uuid": "checkout-draft-001",
                "timbro_document_code": "32",
                "amount_paid": 0,
                "amount_return": 0,
                "amount_tax": 0,
                "amount_total": 0,
            }
        )
        line = self.env["pos.order.line"].create(
            {
                "name": "Checkout line",
                "full_product_name": self.product.display_name,
                "product_id": self.product.id,
                "qty": qty,
                "price_unit": price_unit,
                "discount": discount,
                "price_subtotal": computed["total_excluded"],
                "price_subtotal_incl": computed["total_included"],
                "order_id": order.id,
                "tax_ids": [(6, 0, taxes.ids)],
            }
        )
        order._compute_prices()
        return order, line

    def _ui_order_data(self, uuid):
        price_unit = self.pricelist._get_product_price(self.product, 1)
        tax_values = self.tax.compute_all(price_unit, self.currency, 1)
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
                "payment_method_id": self.e2e_cash_payment_method.id,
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
            "to_invoice": True,
            "timbro_document_code": "32",
        }

    def _sync_sale(
        self,
        uuid,
        *,
        payments=None,
        amount_return=0,
        partner=None,
        document_code="32",
        price_unit=None,
        to_invoice=True,
    ):
        self.pos_session = self.config.current_session_id or self._open_session()
        self.currency = self.pos_session.currency_id
        self.pricelist = self.config.pricelist_id
        order_data = self._ui_order_data(uuid)
        if price_unit is not None:
            tax_values = self.tax.compute_all(price_unit, self.currency, 1)
            order_data["lines"][0][2].update(
                {
                    "price_unit": price_unit,
                    "price_subtotal": tax_values["total_excluded"],
                    "price_subtotal_incl": tax_values["total_included"],
                }
            )
            order_data.update(
                {
                    "amount_paid": tax_values["total_included"],
                    "amount_tax": tax_values["total_included"] - tax_values["total_excluded"],
                    "amount_total": tax_values["total_included"],
                }
            )
            order_data["payment_ids"][0][2]["amount"] = tax_values["total_included"]
        if payments is not None:
            order_data["payment_ids"] = [
                (
                    0,
                    0,
                    {
                        "amount": amount,
                        "name": fields.Datetime.to_string(fields.Datetime.now()),
                        "payment_method_id": method.id,
                    },
                )
                for method, amount in payments
            ]
            order_data["amount_paid"] = sum(amount for _method, amount in payments)
        order_data["amount_return"] = amount_return
        order_data["partner_id"] = partner.id if partner else False
        order_data["timbro_document_code"] = document_code
        order_data["to_invoice"] = to_invoice
        result = self.env["pos.order"].sync_from_ui([order_data])
        return self.env["pos.order"].browse(result["pos.order"][0]["id"])

    def _add_manual_card_method(self):
        card = self.bank_payment_method.copy(default={"name": "Tarjeta"})
        self.config.write({"payment_method_ids": [(4, card.id)]})
        return card

    def test_payment_forms_default_from_the_method_type_unless_chosen(self):
        self.assertEqual(self.e2e_cash_payment_method.timbro_dgii_payment_form, "1")
        self.assertEqual(self.bank_payment_method.timbro_dgii_payment_form, "3")
        self.assertEqual(self.credit_payment_method.timbro_dgii_payment_form, "4")
        transfer = self.bank_payment_method.copy(
            default={
                "name": "Transferencia",
                "timbro_dgii_payment_form": "2",
            }
        )
        self.assertEqual(transfer.timbro_dgii_payment_form, "2")

    def test_payment_form_follows_a_changed_method_type(self):
        method = self.env["pos.payment.method"].new({"name": "Nuevo método", "type": "bank"})
        self.assertEqual(method.timbro_dgii_payment_form, "3")
        method.type = "cash"
        self.assertEqual(method.timbro_dgii_payment_form, "1")

    def test_manual_card_sale_is_declared_as_a_card_payment(self):
        card = self._add_manual_card_method()
        self.assertEqual(card.payment_method_type, "none")
        order = self._sync_sale("timbro-card-0001", payments=[(card, 118.0)])
        self.assertEqual(order.state, "paid")
        self.assertEqual(
            order.account_move._timbro_snapshot()["payment_allocations"],
            [{"method": "3", "amount": "118.00"}],
        )

    def test_taxable_consumer_sale_sends_net_prices_reconciled_to_pos_payment(self):
        order = self._sync_sale("timbro-taxable-consumer-0001", price_unit=250.0)
        move = order.account_move
        snapshot = move._timbro_snapshot()
        self.assertEqual(move.amount_untaxed, 250.0)
        self.assertEqual(move.amount_tax, 45.0)
        self.assertEqual(move.amount_total, 295.0)
        self.assertEqual(snapshot["payment_allocations"], [{"method": "1", "amount": "295.00"}])

        wire = move._timbro_issue_request()["document"]["snapshot"]
        self.assertNotIn("tax_inclusive_amounts", wire)
        self.assertEqual(wire["lines"][0]["billing_indicator"], "1")
        self.assertEqual(wire["lines"][0]["unit_price"], "250.0000")
        self.assertEqual(wire["payment_allocations"], [{"method": "1", "amount": "295.00"}])

    def test_cash_change_is_netted_and_mixed_tenders_keep_one_allocation_each(self):
        card = self._add_manual_card_method()
        cash = self.e2e_cash_payment_method
        change_order = self._sync_sale("timbro-change-0001", payments=[(cash, 500.0)], amount_return=-382.0)
        self.assertTrue(change_order.payment_ids.filtered("is_change"))
        self.assertEqual(
            change_order.account_move._timbro_snapshot()["payment_allocations"],
            [{"method": "1", "amount": "118.00"}],
        )
        mixed_order = self._sync_sale(
            "timbro-mixed-0001",
            payments=[(cash, 200.0), (card, 18.0)],
            amount_return=-100.0,
        )
        self.assertEqual(
            mixed_order.account_move._timbro_snapshot()["payment_allocations"],
            [{"method": "1", "amount": "100.00"}, {"method": "3", "amount": "18.00"}],
        )

    def test_document_type_follows_the_customer_when_the_browser_sends_none(self):
        rnc_customer = self.env["res.partner"].create(
            {
                "name": "Cliente Crédito Fiscal",
                "vat": "101850043",
                "country_id": self.env.ref("base.do").id,
            }
        )
        identified = self._sync_sale("timbro-rnc-0001", partner=rnc_customer, document_code=False)
        self.assertEqual(identified.timbro_document_code, "31")
        anonymous = self._sync_sale("timbro-anon-0001", document_code=False)
        self.assertEqual(anonymous.timbro_document_code, "32")

    def test_a_foreign_tax_id_never_gives_credito_fiscal(self):
        foreign = self.env["res.partner"].create(
            {
                "name": "Cliente extranjero",
                "vat": "X1234567",
                "country_id": self.env.ref("base.us").id,
            }
        )
        self.assertFalse(foreign._timbro_has_domestic_tax_id())
        consumer = self._sync_sale("timbro-foreign-0001", partner=foreign, document_code=False)
        self.assertEqual(consumer.timbro_document_code, "32")
        with self.assertRaisesRegex(ValidationError, "RNC o cédula"):
            self._sync_sale("timbro-foreign-0002", partner=foreign, document_code="31")
        declared_foreign = self.env["res.partner"].create(
            {
                "name": "Pasaporte sin país",
                "vat": "PA1234567",
                "timbro_fiscal_identity_kind": "foreign",
            }
        )
        self.assertFalse(declared_foreign._timbro_has_domestic_tax_id())
        self.assertIn("timbro_fiscal_identity_kind", self.env["res.partner"]._load_pos_data_fields(self.config))

    def _untaxed_sale(self, uuid, partner, treatment, **values):
        self.pos_session = self.config.current_session_id or self._open_session()
        self.currency = self.pos_session.currency_id
        self.pricelist = self.config.pricelist_id
        tax = self.env["account.tax"].create(
            {
                "name": f"POS Timbro {treatment} {uuid}",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": self.company.id,
                "tax_group_id": self.tax_group.id,
                "timbro_tax_treatment": treatment,
            }
        )
        order_data = self._ui_order_data(uuid)
        order_data["lines"][0][2].update(
            {
                "price_subtotal": 100,
                "price_subtotal_incl": 100,
                "tax_ids": [(6, 0, tax.ids)],
            }
        )
        order_data["payment_ids"][0][2]["amount"] = 100
        order_data.update(
            {
                "amount_paid": 100,
                "amount_tax": 0,
                "amount_total": 100,
                "partner_id": partner.id,
                **values,
            }
        )
        result = self.env["pos.order"].sync_from_ui([order_data])
        return self.env["pos.order"].browse(result["pos.order"][0]["id"])

    def _special_regime_sale(self, uuid, partner, treatment="exempt", **values):
        return self._untaxed_sale(
            uuid,
            partner,
            treatment,
            **{
                "timbro_document_code": "44",
                "timbro_special_regime_basis_kind": "special_law",
                "timbro_special_regime_authority_reference": "Ley 8-90",
                **values,
            },
        )

    def _export_sale(self, uuid, partner, treatment="zero_rated", **values):
        return self._untaxed_sale(
            uuid,
            partner,
            treatment,
            **{
                "timbro_document_code": "46",
                "timbro_exporter_kind": "free_zone_business",
                "timbro_export_authority_reference": "CNZFE 123-2026",
                **values,
            },
        )

    def test_special_regime_sale_to_a_contact_invoices_the_company_as_the_e44_buyer(self):
        company_buyer = self.env["res.partner"].create(
            {
                "name": "Zona Franca Industrial",
                "is_company": True,
                "vat": "101850043",
                "country_id": self.env.ref("base.do").id,
                "timbro_e44_buyer_kind": "domestic",
            }
        )
        contact = self.env["res.partner"].create(
            {
                "name": "Compras Zona Franca",
                "parent_id": company_buyer.id,
            }
        )
        self.assertEqual(contact.timbro_commercial_e44_buyer_kind, "domestic")
        self.assertFalse(contact.timbro_foreign_buyer)
        pos_fields = self.env["res.partner"]._load_pos_data_fields(self.config)
        self.assertIn("timbro_commercial_e44_buyer_kind", pos_fields)
        self.assertIn("timbro_foreign_buyer", pos_fields)
        self.assertIn("timbro_tax_treatment", self.env["account.tax"]._load_pos_data_fields(self.config))
        order = self._special_regime_sale("timbro-e44-0001", contact)
        self.assertEqual(order.timbro_document_code, "44")
        move = order.account_move
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.l10n_latam_document_type_id.code, "44")
        self.assertEqual(move.timbro_special_regime_basis_kind, "special_law")
        self.assertEqual(move.timbro_special_regime_authority_reference, "Ley 8-90")
        self.assertIn(move.l10n_latam_document_type_id, move._timbro_conditional_sale_document_types())
        buyer = move._timbro_snapshot()["buyer"]
        self.assertEqual(buyer["identity_kind"], "domestic")
        self.assertEqual(buyer["legal_name"], "Zona Franca Industrial")
        self.assertEqual(buyer["tax_id"], "101850043")
        self.assertEqual(move.timbro_operation_status, "queued")
        self.assertEqual(
            self.env["l10n_do_timbro.outbox"].sudo().search_count([("move_id", "=", move.id)]),
            1,
        )

    def test_special_regime_sale_to_a_diplomat_contact_uses_the_mission_identity(self):
        mission = self.env["res.partner"].create(
            {
                "name": "Embajada de ejemplo",
                "is_company": True,
                "vat": "D123456",
                "country_id": self.env.ref("base.us").id,
                "timbro_e44_buyer_kind": "foreign_diplomat",
            }
        )
        attache = self.env["res.partner"].create(
            {
                "name": "Agregado comercial",
                "parent_id": mission.id,
                "country_id": self.env.ref("base.do").id,
            }
        )
        self.assertTrue(attache.timbro_foreign_buyer)
        order = self._special_regime_sale("timbro-e44-0008", attache)
        buyer = order.account_move._timbro_snapshot()["buyer"]
        self.assertEqual(
            buyer,
            {
                "identity_kind": "foreign_diplomat",
                "foreign_identifier": "D123456",
                "legal_name": "Embajada de ejemplo",
            },
        )
        self.assertEqual(order.account_move.timbro_operation_status, "queued")

    def test_special_regime_sale_is_refused_at_sync_unless_the_e44_mapping_accepts_it(self):
        ordinary = self.env["res.partner"].create(
            {
                "name": "Cliente Crédito Fiscal",
                "vat": "101850043",
                "country_id": self.env.ref("base.do").id,
            }
        )
        with self.assertRaisesRegex(ValidationError, "comprador de regímenes especiales"):
            self._special_regime_sale("timbro-e44-0002", ordinary)
        domestic = self.env["res.partner"].create(
            {
                "name": "Contribuyente con país extranjero",
                "vat": "US-101850043",
                "country_id": self.env.ref("base.us").id,
                "timbro_e44_buyer_kind": "domestic",
            }
        )
        with self.assertRaisesRegex(ValidationError, "RNC o cédula"):
            self._special_regime_sale("timbro-e44-0010", domestic)
        diplomat = self.env["res.partner"].create(
            {
                "name": "Embajada de ejemplo",
                "country_id": self.env.ref("base.us").id,
                "timbro_e44_buyer_kind": "foreign_diplomat",
            }
        )
        with self.assertRaisesRegex(ValidationError, "identidad extranjera y su identificación"):
            self._special_regime_sale("timbro-e44-0003", diplomat)
        diplomat.vat = "D123456"
        with self.assertRaisesRegex(ValidationError, "base legal"):
            self._special_regime_sale(
                "timbro-e44-0004",
                diplomat,
                timbro_special_regime_authority_reference="  ",
            )
        with self.assertRaisesRegex(ValidationError, "base legal"):
            self._special_regime_sale("timbro-e44-0005", diplomat, timbro_special_regime_basis_kind="decree")
        with self.assertRaisesRegex(ValidationError, "impuesto exento"):
            self._special_regime_sale("timbro-e44-0011", diplomat, treatment="itbis_18")
        order = self._special_regime_sale("timbro-e44-0006", diplomat)
        self.assertEqual(order.account_move.l10n_latam_document_type_id.code, "44")
        self.assertEqual(order.account_move._timbro_snapshot()["buyer"]["identity_kind"], "foreign_diplomat")

    def test_paid_special_regime_order_is_revalidated_against_the_buyer_rule(self):
        buyer = self.env["res.partner"].create(
            {
                "name": "Contribuyente régimen especial",
                "vat": "101850043",
                "country_id": self.env.ref("base.do").id,
                "timbro_e44_buyer_kind": "domestic",
            }
        )
        order = self._special_regime_sale("timbro-e44-0007", buyer)
        buyer.timbro_e44_buyer_kind = False
        with self.assertRaisesRegex(ValidationError, "comprador de regímenes especiales"):
            order._timbro_validate_persisted_order()

    def test_export_sale_posts_an_e46_invoice_for_a_foreign_buyer(self):
        importer = self.env["res.partner"].create(
            {
                "name": "Importadora del Norte LLC",
                "is_company": True,
                "vat": "US-99-1234567",
                "country_id": self.env.ref("base.us").id,
            }
        )
        contact = self.env["res.partner"].create(
            {
                "name": "Compras Importadora",
                "parent_id": importer.id,
            }
        )
        order = self._export_sale("timbro-e46-0001", contact)
        self.assertEqual(order.timbro_document_code, "46")
        self.assertEqual(order.timbro_exporter_kind, "free_zone_business")
        move = order.account_move
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.l10n_latam_document_type_id.code, "46")
        self.assertEqual(move.timbro_exporter_kind, "free_zone_business")
        self.assertEqual(move.timbro_export_authority_reference, "CNZFE 123-2026")
        self.assertIn(move.l10n_latam_document_type_id, move._timbro_conditional_sale_document_types())
        self.assertEqual(
            move._timbro_snapshot()["buyer"],
            {
                "identity_kind": "foreign",
                "foreign_identifier": "US-99-1234567",
                "legal_name": "Importadora del Norte LLC",
            },
        )
        self.assertEqual(move.timbro_operation_status, "queued")

    def test_export_sale_is_refused_at_sync_unless_the_e46_mapping_accepts_it(self):
        domestic = self.env["res.partner"].create(
            {
                "name": "Cliente Crédito Fiscal",
                "vat": "101850043",
                "country_id": self.env.ref("base.do").id,
            }
        )
        with self.assertRaisesRegex(ValidationError, "cliente del exterior"):
            self._export_sale("timbro-e46-0002", domestic)
        importer = self.env["res.partner"].create(
            {
                "name": "Importadora sin identificación",
                "country_id": self.env.ref("base.us").id,
            }
        )
        with self.assertRaisesRegex(ValidationError, "cliente del exterior"):
            self._export_sale("timbro-e46-0003", importer)
        importer.vat = "US-99-1234567"
        with self.assertRaisesRegex(ValidationError, "clasificación de exportador"):
            self._export_sale("timbro-e46-0004", importer, timbro_exporter_kind="importer")
        with self.assertRaisesRegex(ValidationError, "clasificación de exportador"):
            self._export_sale("timbro-e46-0005", importer, timbro_export_authority_reference=" ")
        with self.assertRaisesRegex(ValidationError, "tasa cero"):
            self._export_sale("timbro-e46-0006", importer, treatment="exempt")

    def test_eligibility_of_other_document_types_is_not_kept_on_the_order(self):
        rnc_customer = self.env["res.partner"].create(
            {
                "name": "Cliente Crédito Fiscal",
                "vat": "101850043",
                "country_id": self.env.ref("base.do").id,
            }
        )
        order = self._untaxed_sale(
            "timbro-e31-eligibility",
            rnc_customer,
            "exempt",
            timbro_document_code="31",
            timbro_special_regime_basis_kind="special_law",
            timbro_special_regime_authority_reference="Ley 8-90",
            timbro_government_entity_kind="central_government",
            timbro_government_authority_reference="Decreto 1-26",
            timbro_exporter_kind="national_exporter",
            timbro_export_authority_reference="CEI-RD 1",
        )
        self.assertEqual(order.timbro_document_code, "31")
        for field_name in (
            "timbro_special_regime_basis_kind",
            "timbro_special_regime_authority_reference",
            "timbro_government_entity_kind",
            "timbro_government_authority_reference",
            "timbro_exporter_kind",
            "timbro_export_authority_reference",
        ):
            self.assertFalse(order[field_name], field_name)

    def test_checkout_never_reserves_a_special_regime_or_export_sale(self):
        order, _line = self._draft_checkout_order()
        for code in ("44", "46"):
            order.timbro_document_code = code
            with self.assertRaisesRegex(ValueError, f"E{code} is not available in the payer Checkout flow"):
                self.env["pos_timbro.checkout_attempt"]._create_for_order(order)

    def test_checkout_never_reserves_a_sale_whose_itbis_timbro_cannot_reconcile(self):
        included = self.tax.copy({"name": "ITBIS 18 incluido", "price_include_override": "tax_included"})
        order, _line = self._draft_checkout_order(taxes=included, price_unit=100)
        with self.assertRaisesRegex(UserError, "100.01"):
            self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        self.assertFalse(self.env["pos_timbro.checkout_attempt"].search([("order_id", "=", order.id)]))

        order.lines.write({"price_unit": 118, "price_subtotal": 100, "price_subtotal_incl": 118})
        order._compute_prices()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        self.assertEqual(attempt.state, "reserved")

    def test_anonymous_consumer_sale_at_the_threshold_is_refused(self):
        with self.assertRaisesRegex(ValidationError, "RD\\$250,000 o más"):
            self._sync_sale("timbro-250k-0001", price_unit=211864.41)

    def test_consumer_identity_threshold_converts_the_order_currency_to_dop(self):
        eur = self.env.ref("base.EUR")
        self.env["res.currency.rate"].search([("currency_id", "=", eur.id)]).unlink()
        self.env["res.currency.rate"].create(
            {
                "currency_id": eur.id,
                "company_id": self.company.id,
                "name": fields.Date.today(),
                "rate": 1 / 70,
            }
        )
        values = {
            "config_id": self.pos_config_eur.id,
            "company_id": self.company.id,
            "date_order": fields.Datetime.now(),
        }
        below = self.env["pos.order"].new({**values, "amount_total": 3571.42})
        at_or_above = self.env["pos.order"].new({**values, "amount_total": 3571.43})
        self.assertFalse(below._timbro_requires_consumer_identity())
        self.assertTrue(at_or_above._timbro_requires_consumer_identity())

    def test_sync_never_refuses_a_paid_order_for_numbering_readiness(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_fiscal_readiness_state": "action_required",
            }
        )
        order = self._sync_sale("timbro-not-ready-0001")
        self.assertEqual(order.state, "paid")
        self.assertEqual(order.account_move.state, "posted")
        self.assertEqual(
            self.env["l10n_do_timbro.outbox"].sudo().search_count([("move_id", "=", order.account_move.id)]),
            1,
        )

    def test_cash_rounding_stays_outside_the_fiscal_total_and_the_cash_allocation(self):
        rounding = self.env["account.cash.rounding"].create(
            {
                "name": "Peso entero",
                "rounding": 1.0,
                "rounding_method": "HALF-UP",
                "profit_account_id": self.company_data["default_account_revenue"].id,
                "loss_account_id": self.company_data["default_account_expense"].id,
            }
        )
        self.config.write({"cash_rounding": True, "rounding_method": rounding.id, "only_round_cash_method": True})
        order = self._sync_sale(
            "timbro-cash-rounding-0001",
            price_unit=100.5,
            payments=[(self.e2e_cash_payment_method, 119.0)],
        )
        move = order.account_move
        self.assertEqual(move.state, "posted")
        self.assertAlmostEqual(move.amount_total, 119.0, places=2)
        snapshot = move._timbro_snapshot()
        self.assertAlmostEqual(snapshot["amount_total"], 118.59, places=2)
        self.assertEqual(snapshot["payment_allocations"], [{"method": "1", "amount": "118.59"}])
        row = self.env["l10n_do_timbro.outbox"].sudo().search([("move_id", "=", move.id)])
        self.assertEqual(row.state, "pending")
        wire = json.loads(row.payload_json)["document"]["snapshot"]
        self.assertEqual(wire["lines"][0]["unit_price"], "100.5000")
        self.assertEqual(wire["payment_allocations"], [{"method": "1", "amount": "118.59"}])

    def test_paid_sale_whose_totals_timbro_would_compute_differently_is_held_not_refused(self):
        included = self.tax.copy({"name": "POS Timbro ITBIS 18 incluido", "price_include_override": "tax_included"})
        self.tax = included
        order = self._sync_sale("timbro-unreconcilable-0001", price_unit=100.0)
        self.assertEqual(order.state, "paid")
        move = order.account_move
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.timbro_operation_status, "blocked")
        self.assertEqual(move.timbro_last_error_code, "fiscal_totals_mismatch")
        row = self.env["l10n_do_timbro.outbox"].sudo().search([("move_id", "=", move.id)])
        self.assertEqual(row.state, "blocked")
        self.assertEqual(row.last_error_code, "fiscal_totals_mismatch")
        self.assertIn("100.01", row.last_error_message)
        self.assertEqual(order.timbro_fiscal_state, "action_required")

    def test_a_paid_sale_waits_in_the_outbox_until_its_type_is_ready(self):
        readiness = (
            self.env["l10n_do_timbro.numbering_readiness"]
            .sudo()
            .with_context(
                l10n_do_timbro_readiness_internal=True,
            )
        )
        readiness.create(
            [
                {"company_id": self.company.id, "document_type": code, "status": status}
                for code, status in (("31", "ready"), ("32", "action_required"), ("34", "ready"), ("45", "ready"))
            ]
        )
        order = self._sync_sale("timbro-held-0001")
        Outbox = self.env["l10n_do_timbro.outbox"].sudo()
        row = Outbox.search([("move_id", "=", order.account_move.id)])
        self.assertEqual(row.state, "pending")

        class FakeClient:
            issued = []

            def issue(self, payload):
                self.issued.append(payload)
                return {
                    "id": "123e4567-e89b-12d3-a456-426614174222",
                    "outcome": {"outcome": "processing"},
                    "signed_document": {"status": "pending"},
                    "printed_representation": {"status": "pending", "stage": "rendering"},
                }

        with patch.object(type(Outbox), "_client", return_value=FakeClient()):
            self.assertFalse(Outbox._claim_next(self.company.ids))
            row.invalidate_recordset()
            self.assertEqual(row.state, "pending")
            self.assertEqual(row.last_error_code, "numbering_not_ready")

            self.company._timbro_apply_readiness(
                {
                    "legal_issuer_id": "issuer_test",
                    "issuer_tax_id": self.company._timbro_company_tax_id(),
                    "custody_status": "ready",
                    "rows": [
                        {"document_type": code, "status": "ready", "effective_on": fields.Date.today()}
                        for code in ("31", "32", "33", "34", "41", "43", "44", "45", "46", "47")
                    ],
                }
            )
            row.invalidate_recordset()
            self.assertFalse(row.last_error_code)
            claimed = Outbox._claim_next(self.company.ids)
            self.assertEqual(claimed, row)
            claimed._process_claimed()
            self.assertFalse(Outbox._claim_next(self.company.ids))
        row.invalidate_recordset()
        self.assertEqual(len(FakeClient.issued), 1)
        self.assertEqual(row.state, "retry")
        self.assertEqual(row.operation_id, "123e4567-e89b-12d3-a456-426614174222")

    def test_a_disconnected_company_holds_its_outbox(self):
        self.env["l10n_do_timbro.numbering_readiness"].sudo().with_context(
            l10n_do_timbro_readiness_internal=True,
        ).create(
            [
                {"company_id": self.company.id, "document_type": code, "status": "ready"}
                for code in ("31", "32", "34", "45")
            ]
        )
        order = self._sync_sale("timbro-held-0002")
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_connection_state": "key_rejected",
            }
        )
        Outbox = self.env["l10n_do_timbro.outbox"].sudo()
        with patch.object(type(Outbox), "_process_claimed") as process:
            Outbox._cron_drain()
        process.assert_not_called()
        row = Outbox.search([("move_id", "=", order.account_move.id)])
        self.assertEqual(row.state, "pending")
        self.assertEqual(row.attempt_count, 0)

    def test_an_assigned_e_ncf_is_not_an_issued_sale(self):
        order = self._sync_sale("timbro-numbered-0001")
        move = order.account_move.sudo().with_context(l10n_do_timbro_internal_projection=True)
        move.write(
            {
                "timbro_operation_status": "processing",
                "timbro_fiscal_number": "E320000000112",
            }
        )
        self.assertEqual(order.timbro_fiscal_state, "fiscal_pending")
        self.assertFalse(order.timbro_receipt_fiscal_number)
        self.assertNotIn("E320000000112", str(order.order_receipt_generate_html()))
        move.write({"timbro_operation_status": "accepted"})
        self.assertEqual(order.timbro_fiscal_state, "fiscal_pending")
        self.assertFalse(order.timbro_receipt_fiscal_number)
        move.write({"timbro_operation_status": "rejected"})
        self.assertEqual(order.timbro_fiscal_state, "action_required")
        self.assertFalse(order.timbro_receipt_fiscal_number)
        self.assertIn("Fiscal review required", str(order.order_receipt_generate_html()))
        move.write(
            {
                "timbro_operation_id": "123e4567-e89b-12d3-a456-426614174099",
                "timbro_operation_status": "accepted_with_findings",
                "timbro_source_id": "source_pos_artifact_projection_test",
                "timbro_source_version": "v1",
                "timbro_accepted_at": "2026-09-11T07:00:00Z",
                "timbro_printed_representation_artifact_id": "pdf_artifact_pos_projection_test",
            }
        )
        self.assertEqual(order.timbro_fiscal_state, "fiscal_pending")
        self.assertFalse(order.timbro_receipt_fiscal_number)
        move.write({"timbro_signed_document_artifact_id": "xml_artifact_pos_projection_test"})
        self.assertEqual(order.timbro_fiscal_state, "fiscal_issued")
        self.assertEqual(order.timbro_receipt_fiscal_number, "E320000000112")
        self.assertIn("E320000000112", str(order.order_receipt_generate_html()))

    def test_unknown_fiscal_outcome_is_not_shown_as_pending(self):
        order = self._sync_sale("timbro-unknown-0001")
        order.account_move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_operation_status": "outcome_unknown",
            }
        )
        self.assertEqual(order.timbro_fiscal_state, "fiscal_unknown")
        state_labels = dict(order._fields["timbro_fiscal_state"]._description_selection(self.env))
        self.assertEqual(state_labels["fiscal_unknown"], "Factura sin confirmar")
        html = str(order.order_receipt_generate_html())
        self.assertIn("Fiscal status unconfirmed", html)
        self.assertNotIn("Electronic invoice pending", html)
        self.assertNotIn("Pídela en caja", html)

    def test_spanish_receipt_keeps_unknown_and_rejected_fiscal_results_distinct(self):
        self.env["res.lang"]._activate_lang("es_ES")
        self.env["ir.module.module"].search([("name", "=", "pos_timbro")])._update_translations(filter_lang="es_ES")
        order = self._sync_sale("timbro-receipt-spanish-states").with_context(lang="es_ES")
        move = order.account_move.sudo().with_context(l10n_do_timbro_internal_projection=True)
        move.write(
            {
                "timbro_operation_status": "outcome_unknown",
                "timbro_fiscal_number": "E320000000113",
            }
        )
        unknown_receipt = str(order.order_receipt_generate_html())
        self.assertIn("Estado fiscal sin confirmar", unknown_receipt)
        self.assertNotIn("Factura electrónica pendiente", unknown_receipt)
        self.assertNotIn("E320000000113", unknown_receipt)

        move.write({"timbro_operation_status": "rejected"})
        rejected_receipt = str(order.order_receipt_generate_html())
        self.assertIn("Revisión fiscal necesaria", rejected_receipt)
        self.assertNotIn("Estado fiscal sin confirmar", rejected_receipt)
        self.assertNotIn("E320000000113", rejected_receipt)

    def test_session_open_warns_about_register_types_that_are_not_ready(self):
        readiness = (
            self.env["l10n_do_timbro.numbering_readiness"]
            .sudo()
            .with_context(
                l10n_do_timbro_readiness_internal=True,
            )
        )
        rows = readiness.create(
            [{"company_id": self.company.id, "document_type": code, "status": "ready"} for code in ("31", "32", "45")]
        )
        self.assertEqual(
            self.config._timbro_readiness_warning(),
            "Todavía no puedes emitir Notas de Crédito (E34). Las ventas a Consumidor final, "
            "con Crédito fiscal y a entidades gubernamentales sí funcionan.",
        )
        rows.filtered(lambda row: row.document_type == "31").write({"status": "action_required"})
        self.assertEqual(
            self.config._timbro_readiness_warning(),
            "Todavía no puedes emitir Facturas de Crédito Fiscal (E31) ni Notas de Crédito (E34). "
            "Las ventas a Consumidor final y a entidades gubernamentales sí funcionan.",
        )
        rows.write({"status": "action_required"})
        nothing_ready = "Todavía no puedes emitir facturas. Las ventas se registran y sus facturas quedan pendientes."
        self.assertEqual(self.config._timbro_readiness_warning(), nothing_ready)
        rows.write({"status": "ready"})
        readiness.create({"company_id": self.company.id, "document_type": "34", "status": "ready"})
        self.assertFalse(self.config._timbro_readiness_warning())
        self.company.vat = "101850043"
        self.assertEqual(self.company.timbro_setup_state, "issuer_mismatch")
        self.assertEqual(self.config._timbro_readiness_warning(), nothing_ready)
        self.company.vat = self.company.timbro_issuer_tax_id
        self.assertFalse(self.config._timbro_readiness_warning())
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_connection_state": "key_rejected",
            }
        )
        self.assertEqual(self.config._timbro_readiness_warning(), nothing_ready)

    def test_browser_receives_only_the_register_settings_it_needs(self):
        self._enable_checkout()
        values = self.env["pos.config"]._load_pos_data_read(self.config, self.config)[0]
        timbro_keys = {
            key for key in values if key.startswith(("timbro_", "checkout_")) or key == "l10n_do_pos_fiscal_family"
        }
        self.assertEqual(
            timbro_keys,
            {
                "l10n_do_pos_fiscal_family",
                "checkout_enabled",
                "checkout_payment_method_id",
            },
        )
        company_fields = self.env["res.company"]._load_pos_data_fields(self.config)
        self.assertIn("timbro_final_consumer_partner_id", company_fields)
        company_values = self.company.read(company_fields, load=False)[0]
        self.assertEqual(company_values["timbro_final_consumer_partner_id"], self.anonymous.id)
        self.assertEqual(values["_timbro_consumer_identity_threshold"], 250000)
        self.assertIn("Todavía no puedes emitir", values["_timbro_readiness_warning"])

    def test_shared_fiscal_family_is_the_only_route_switch(self):
        self.assertNotIn("timbro_enabled", self.env["pos.config"]._fields)
        self.assertNotIn("timbro_anonymous_partner_id", self.env["pos.config"]._fields)
        self.assertEqual(self.config.l10n_do_pos_fiscal_family, "e")
        self.assertIn(
            self.config,
            self.env["pos.config"].search([("l10n_do_pos_fiscal_family", "=", "e")]),
        )

        families = {
            value
            for value, _label in self.env["pos.config"]
            ._fields["l10n_do_pos_fiscal_family"]
            ._description_selection(self.env)
        }
        b_config = self.env["pos.config"]
        if "b" in families:
            b_config = self.config.copy(default={"name": "POS B family", "l10n_do_pos_fiscal_family": "b"})
            self.assertEqual(b_config.l10n_do_pos_fiscal_family, "b")
        commercial_config = self.config.copy(
            default={"name": "POS without fiscal route", "l10n_do_pos_fiscal_family": False}
        )
        disabled_configs = self.env["pos.config"].search(
            ["|", ("l10n_do_pos_fiscal_family", "=", False), ("l10n_do_pos_fiscal_family", "!=", "e")]
        )
        if b_config:
            self.assertIn(b_config, disabled_configs)
        self.assertIn(commercial_config, disabled_configs)

    def _close_order_session(self, order):
        session = order.session_id
        closing_data = session.get_closing_control_data()
        cash_method = session.config_id._get_cash_payment_method()
        session.close_session_from_ui({cash_method.id: closing_data["default_cash_details"]["payment_amount"]})
        self.assertEqual(session.state, "closed")

    def test_paid_accepted_e_sale_does_not_block_a_fiscal_route_change(self):
        order = self._sync_sale("timbro-route-resolved-paid-0001")
        self.assertEqual(order.state, "paid")
        move = order.account_move.sudo().with_context(l10n_do_timbro_internal_projection=True)
        self.assertTrue(move.timbro_source_id)
        move.write(
            {
                "timbro_operation_id": "123e4567-e89b-12d3-a456-426614174301",
                "timbro_operation_status": "accepted",
                "timbro_fiscal_number": "E320000000301",
                "timbro_accepted_at": "2026-09-30T09:00:00Z",
                "timbro_signed_document_artifact_id": "xml_artifact_route_resolved_paid",
            }
        )
        self._close_order_session(order)
        order.write({"state": "paid"})
        order.invalidate_recordset()

        families = self.env["pos.config"]._fields["l10n_do_pos_fiscal_family"]._description_selection(self.env)
        target_family = "b" if any(value == "b" for value, _label in families) else False
        self.assertEqual(order.state, "paid")
        self.assertFalse(order._l10n_do_pos_fiscal_route_is_unresolved())
        self.config.write({"l10n_do_pos_fiscal_family": target_family})

        self.assertEqual(self.config.l10n_do_pos_fiscal_family, target_family)
        self.assertEqual(order.l10n_do_pos_fiscal_family, "e")

    def test_done_unknown_e_sale_blocks_a_fiscal_route_change(self):
        order = self._sync_sale("timbro-route-unresolved-done-0001")
        order.account_move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {"timbro_operation_status": "outcome_unknown"}
        )
        self._close_order_session(order)
        order.write({"state": "done"})
        order.invalidate_recordset()

        self.assertEqual(order.state, "done")
        self.assertEqual(order.account_move.timbro_operation_status, "outcome_unknown")
        self.assertTrue(order._l10n_do_pos_fiscal_route_is_unresolved())
        with self.assertRaisesRegex(UserError, "Resolve pending fiscal outcomes"):
            self.config.write({"l10n_do_pos_fiscal_family": False})

        self.assertEqual(self.config.l10n_do_pos_fiscal_family, "e")
        self.assertEqual(order.l10n_do_pos_fiscal_family, "e")

    def test_non_e_series_route_does_not_enter_the_timbro_sender(self):
        order = self.env["pos.order"].new({"l10n_do_pos_fiscal_family": "b"})
        outbox = self.env["l10n_do_timbro.outbox"]
        with patch.object(type(outbox), "_create_from_pos_order") as create_source:
            with self.assertRaises(UserError):
                order._l10n_do_pos_issue_fiscal_document()
        create_source.assert_not_called()

    def _run_legacy_route_migration(self):
        migration_path = Path(__file__).parents[1] / "migrations/20.0.1.1.0/pre-migration.py"
        spec = importlib.util.spec_from_file_location("pos_timbro_pre_migration", migration_path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        migration.migrate(self.env.cr, "20.0.1.0.0")

    def _ensure_legacy_timbro_column(self):
        self.env.cr.execute(
            """SELECT 1 FROM information_schema.columns
                 WHERE table_schema = current_schema()
                   AND table_name = 'pos_config'
                   AND column_name = 'timbro_enabled'"""
        )
        if not self.env.cr.fetchone():
            self.env.cr.execute("ALTER TABLE pos_config ADD COLUMN timbro_enabled boolean")

    def test_route_upgrade_preserves_disabled_config_evidence(self):
        order = self._sync_sale("timbro-route-upgrade-disabled-config")
        session = order.session_id
        enabled_config = self.config.copy(
            default={"name": "POS enabled by legacy route", "l10n_do_pos_fiscal_family": False}
        )
        with self.env.cr.savepoint():
            self._ensure_legacy_timbro_column()
            self.env.cr.execute(
                "UPDATE pos_config SET timbro_enabled = FALSE, l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                [self.config.id],
            )
            self.env.cr.execute(
                "UPDATE pos_config SET timbro_enabled = TRUE, l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                [enabled_config.id],
            )
            self.env.cr.execute(
                "UPDATE pos_session SET l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                [session.id],
            )
            self.env.cr.execute(
                "UPDATE pos_order SET l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                [order.id],
            )
            self._run_legacy_route_migration()

        self.config.invalidate_recordset(["l10n_do_pos_fiscal_family"])
        enabled_config.invalidate_recordset(["l10n_do_pos_fiscal_family"])
        session.invalidate_recordset(["l10n_do_pos_fiscal_family"])
        order.invalidate_recordset(["l10n_do_pos_fiscal_family"])
        self.assertFalse(self.config.l10n_do_pos_fiscal_family)
        self.assertEqual(enabled_config.l10n_do_pos_fiscal_family, "e")
        self.assertEqual(session.l10n_do_pos_fiscal_family, "e")
        self.assertEqual(order.l10n_do_pos_fiscal_family, "e")

    def test_route_upgrade_does_not_relabel_closed_ordinary_history_from_current_config(self):
        ordinary_journal = self.company_data["default_journal_cash"].copy(
            default={"name": "POS ordinary history cash", "code": "TORH"}
        )
        ordinary_payment_method = self.cash_payment_method.copy(
            default={
                "name": "POS ordinary history cash",
                "journal_id": ordinary_journal.id,
                "config_ids": [(5, 0, 0)],
            }
        )
        ordinary_config = self.config.copy(
            default={
                "name": "POS ordinary history before Timbro was enabled",
                "l10n_do_pos_fiscal_family": False,
                "payment_method_ids": [(6, 0, ordinary_payment_method.ids)],
            }
        )
        self.config = ordinary_config
        self.pos_session = self._open_session()
        self.currency = self.pos_session.currency_id
        self.pricelist = ordinary_config.pricelist_id
        order_data = self._ui_order_data("timbro-route-upgrade-ordinary-history")
        order_data.pop("timbro_document_code")
        order_data["to_invoice"] = False
        order_data["payment_ids"][0][2]["payment_method_id"] = ordinary_payment_method.id
        result = self.env["pos.order"].sync_from_ui([order_data])
        order = self.env["pos.order"].browse(result["pos.order"][0]["id"])
        session = order.session_id
        self.assertFalse(order.l10n_do_pos_fiscal_family)
        self.assertFalse(order.timbro_document_code)
        self.assertEqual(self.env["l10n_do_timbro.outbox"].search_count([("pos_order_id", "=", order.id)]), 0)

        self._close_order_session(order)
        with self.env.cr.savepoint():
            self._ensure_legacy_timbro_column()
            self.env.cr.execute(
                "UPDATE pos_config SET timbro_enabled = TRUE, l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                [ordinary_config.id],
            )
            self.env.cr.execute(
                "UPDATE pos_session SET l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                [session.id],
            )
            self.env.cr.execute(
                "UPDATE pos_order SET l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                [order.id],
            )
            self._run_legacy_route_migration()

        ordinary_config.invalidate_recordset(["l10n_do_pos_fiscal_family"])
        session.invalidate_recordset(["l10n_do_pos_fiscal_family"])
        order.invalidate_recordset(["l10n_do_pos_fiscal_family"])
        self.assertEqual(ordinary_config.l10n_do_pos_fiscal_family, "e")
        self.assertFalse(session.l10n_do_pos_fiscal_family)
        self.assertFalse(order.l10n_do_pos_fiscal_family)

    def test_route_upgrade_refuses_an_active_legacy_e_session_without_retained_route(self):
        session = self._open_session()
        with self.assertRaisesRegex(RuntimeError, "finish, reconcile, and close active POS sessions"):
            with self.env.cr.savepoint():
                self._ensure_legacy_timbro_column()
                self.env.cr.execute(
                    "UPDATE pos_config SET timbro_enabled = TRUE, l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                    [self.config.id],
                )
                self.env.cr.execute(
                    "UPDATE pos_session SET l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                    [session.id],
                )
                self._run_legacy_route_migration()

        self.assertEqual(session.state, "opened")

    def test_route_upgrade_refuses_a_b_session_with_e_series_history(self):
        order = self._sync_sale("timbro-route-upgrade-conflicting-session")
        with self.assertRaisesRegex(RuntimeError, "session has conflicting B and retained E-series evidence"):
            with self.env.cr.savepoint():
                self._ensure_legacy_timbro_column()
                self.env.cr.execute(
                    "UPDATE pos_config SET timbro_enabled = FALSE, l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                    [self.config.id],
                )
                self.env.cr.execute(
                    "UPDATE pos_session SET l10n_do_pos_fiscal_family = 'b' WHERE id = %s",
                    [order.session_id.id],
                )
                self._run_legacy_route_migration()

    def test_route_upgrade_classifies_retained_checkout_evidence(self):
        order, _line = self._draft_checkout_order()
        self.env["pos_timbro.checkout_attempt"].create(
            {
                "order_id": order.id,
                "environment": "test",
                "source_id": "migration-checkout-evidence-source",
                "source_version": "checkout-migration-evidence",
                "source_hash": "b" * 64,
                "request_json": {
                    "invoicing": {"allowedTypes": ["consumer"]},
                    "sale": {"reference": "MIGRATION-EVIDENCE"},
                },
                "sale_json": {"reference": "MIGRATION-EVIDENCE"},
                "amount": order.amount_total,
                "idempotency_key": "migration-checkout-evidence-key",
            }
        )
        with self.env.cr.savepoint():
            self._ensure_legacy_timbro_column()
            self.env.cr.execute(
                "UPDATE pos_config SET timbro_enabled = FALSE, l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                [self.config.id],
            )
            self.env.cr.execute(
                "UPDATE pos_session SET l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                [order.session_id.id],
            )
            self.env.cr.execute(
                "UPDATE pos_order SET l10n_do_pos_fiscal_family = NULL, timbro_document_code = NULL WHERE id = %s",
                [order.id],
            )
            self._run_legacy_route_migration()

        order.invalidate_recordset(["l10n_do_pos_fiscal_family"])
        order.session_id.invalidate_recordset(["l10n_do_pos_fiscal_family"])
        self.assertEqual(order.l10n_do_pos_fiscal_family, "e")
        self.assertEqual(order.session_id.l10n_do_pos_fiscal_family, "e")

    def test_route_upgrade_refuses_unclassified_checkout_attempt(self):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"].create(
            {
                "order_id": order.id,
                "environment": "test",
                "source_id": "migration-unclassified-checkout-source",
                "source_version": "checkout-migration-test",
                "source_hash": "a" * 64,
                "request_json": {"sale": {"reference": "MIGRATION-UNCLASSIFIED"}},
                "sale_json": {"reference": "MIGRATION-UNCLASSIFIED"},
                "amount": order.amount_total,
                "idempotency_key": "migration-unclassified-checkout-key",
            }
        )
        self.assertTrue(attempt)
        with self.assertRaisesRegex(RuntimeError, "Checkout attempt has no retained E-series evidence"):
            with self.env.cr.savepoint():
                self._ensure_legacy_timbro_column()
                self.env.cr.execute(
                    "UPDATE pos_config SET timbro_enabled = TRUE, l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                    [self.config.id],
                )
                self.env.cr.execute(
                    "UPDATE pos_session SET l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                    [order.session_id.id],
                )
                self.env.cr.execute(
                    "UPDATE pos_order SET l10n_do_pos_fiscal_family = NULL, timbro_document_code = NULL WHERE id = %s",
                    [order.id],
                )
                self._run_legacy_route_migration()

    def test_route_upgrade_refuses_null_or_empty_checkout_allowed_types(self):
        invalid_types = (None, [], ["E32"], [None], "consumer", {"type": "consumer"})
        for index, allowed_types in enumerate(invalid_types, start=1):
            with self.assertRaisesRegex(RuntimeError, "Checkout attempt has no retained E-series evidence"):
                with self.env.cr.savepoint():
                    order, _line = self._draft_checkout_order()
                    self.env["pos_timbro.checkout_attempt"].create(
                        {
                            "order_id": order.id,
                            "environment": "test",
                            "source_id": f"migration-invalid-checkout-source-{index}",
                            "source_version": f"checkout-invalid-types-{index}",
                            "source_hash": str(index) * 64,
                            "request_json": {
                                "invoicing": {"allowedTypes": allowed_types},
                                "sale": {"reference": f"MIGRATION-INVALID-TYPES-{index}"},
                            },
                            "sale_json": {"reference": f"MIGRATION-INVALID-TYPES-{index}"},
                            "amount": order.amount_total,
                            "idempotency_key": f"migration-invalid-types-key-{index}",
                        }
                    )
                    self._ensure_legacy_timbro_column()
                    self.env.cr.execute(
                        "UPDATE pos_config SET timbro_enabled = TRUE, l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                        [self.config.id],
                    )
                    self.env.cr.execute(
                        "UPDATE pos_session SET l10n_do_pos_fiscal_family = NULL WHERE id = %s",
                        [order.session_id.id],
                    )
                    self.env.cr.execute(
                        "UPDATE pos_order SET l10n_do_pos_fiscal_family = NULL, timbro_document_code = NULL "
                        "WHERE id = %s",
                        [order.id],
                    )
                    self._run_legacy_route_migration()

    def test_anonymous_partner_is_company_scoped_and_tax_id_free(self):
        self.assertEqual(self.config.company_id.timbro_final_consumer_partner_id, self.anonymous)
        with self.assertRaises(ValidationError):
            self.anonymous.vat = "101010101"
        taxpayer = self.env["res.partner"].create(
            {
                "name": "Consumidor inválido con RNC",
                "vat": "101010101",
                "company_id": self.company.id,
            }
        )
        with self.assertRaises(ValidationError):
            self.company.timbro_final_consumer_partner_id = taxpayer

    def test_existing_order_keeps_its_partner_when_company_consumer_changes(self):
        order = self._sync_sale("timbro-company-consumer-change")
        replacement = self.env["res.partner"].create(
            {
                "name": "Consumidor final actualizado",
                "company_id": self.company.id,
            }
        )
        self.company.timbro_final_consumer_partner_id = replacement
        order.invalidate_recordset(["partner_id"])
        self.assertEqual(order.partner_id, self.anonymous)
        self.assertEqual(self.config.company_id.timbro_final_consumer_partner_id, replacement)

    def test_checkout_durable_records_have_company_rules(self):
        for xmlid in (
            "pos_timbro.rule_checkout_attempt_company",
            "pos_timbro.rule_checkout_allocation_company",
            "pos_timbro.rule_fiscal_reference_outbox_company",
            "pos_timbro.rule_checkout_refund_company",
        ):
            self.assertIn("company_ids", self.env.ref(xmlid).domain)

    def test_other_company_pos_user_cannot_read_checkout_attempt(self):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"].create(
            {
                "order_id": order.id,
                "environment": "test",
                "source_id": "odoo:company:isolation-test",
                "source_version": "isolation-test",
                "source_hash": "c" * 64,
                "request_json": {"sale": {"reference": "ISOLATION-1"}},
                "sale_json": {"reference": "ISOLATION-1"},
                "amount": 100,
                "idempotency_key": "checkout-isolation-test-key",
            }
        )
        other_company = self.env["res.company"].create({"name": "Timbro POS other company"})
        other_user = (
            self.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Other company cashier",
                    "login": "timbro-other-company-cashier",
                    "company_id": other_company.id,
                    "company_ids": [(6, 0, other_company.ids)],
                    "group_ids": [(6, 0, self.env.ref("point_of_sale.group_pos_user").ids)],
                }
            )
        )
        Attempt = self.env["pos_timbro.checkout_attempt"].with_user(other_user)
        self.assertFalse(Attempt.search([("id", "=", attempt.id)]))
        with self.assertRaises(AccessError):
            Attempt.browse(attempt.id).read(["state"])

    def test_paid_pos_sync_and_session_close_keep_one_invoice_payment_and_outbox(self):
        session = self._open_session()
        self.pos_session = session
        self.currency = session.currency_id
        self.pricelist = self.config.pricelist_id
        order_data = self._ui_order_data("timbro-e2e-0001")
        first = self.env["pos.order"].sync_from_ui([deepcopy(order_data)])
        order = self.env["pos.order"].browse(first["pos.order"][0]["id"])
        self.assertEqual(order.state, "paid")
        self.assertTrue(order.account_move)
        self.assertEqual(order.account_move.state, "posted")
        self.assertEqual(order.account_move.l10n_latam_document_type_id.code, "32")
        self.assertEqual(order.timbro_fiscal_state, "fiscal_pending")
        self.assertEqual(
            order.account_move._timbro_snapshot()["payment_allocations"],
            [{"method": "1", "amount": "118.00"}],
        )

        invoice_id = order.account_move.id
        payment_count = self.env["pos.payment"].search_count([("pos_order_id", "=", order.id)])
        outbox_domain = [("move_id", "=", invoice_id)]
        outbox = self.env["l10n_do_timbro.outbox"].sudo()
        self.assertEqual(outbox.search_count(outbox_domain), 1)

        second = self.env["pos.order"].sync_from_ui([deepcopy(order_data)])
        order.invalidate_recordset()
        self.assertEqual(second["pos.order"][0]["id"], order.id)
        self.assertEqual(order.account_move.id, invoice_id)
        self.assertEqual(self.env["account.move"].search_count([("id", "=", invoice_id)]), 1)
        self.assertEqual(self.env["pos.payment"].search_count([("pos_order_id", "=", order.id)]), payment_count)
        self.assertEqual(outbox.search_count(outbox_domain), 1)

        with self.assertRaises(UserError):
            order.write({"timbro_document_code": "31"})

        closing_data = session.get_closing_control_data()
        cash_method = self.config._get_cash_payment_method()
        session.close_session_from_ui({cash_method.id: closing_data["default_cash_details"]["payment_amount"]})
        self.assertEqual(session.state, "closed")
        related_moves = session._get_related_account_moves()
        self.assertTrue(related_moves)
        for move in related_moves:
            self.assertEqual(move.state, "posted")
            self.assertAlmostEqual(sum(move.line_ids.mapped("balance")), 0, places=2)
        self.assertFalse(
            session.move_ids.line_ids.filtered(
                lambda line: line.account_id.account_type in ("income", "income_other") and line.balance
            )
        )
        self.assertEqual(order.account_move.id, invoice_id)
        self.assertEqual(self.env["pos.payment"].search_count([("pos_order_id", "=", order.id)]), payment_count)
        self.assertEqual(outbox.search_count(outbox_domain), 1)

    def test_paid_pos_sync_with_changed_amounts_after_invoice_is_refused(self):
        session = self._open_session()
        self.pos_session = session
        self.currency = session.currency_id
        self.pricelist = self.config.pricelist_id
        order_data = self._ui_order_data("timbro-e2e-tip-later")
        first = self.env["pos.order"].sync_from_ui([deepcopy(order_data)])
        order = self.env["pos.order"].browse(first["pos.order"][0]["id"])
        self.assertTrue(order.account_move)

        changed = deepcopy(order_data)
        extra_line = deepcopy(changed["lines"][0])
        extra_line[2].update({"id": 2, "price_unit": 50})
        changed["lines"].append(extra_line)
        changed["amount_total"] += 50
        changed["amount_paid"] += 50
        changed["payment_ids"].append(
            (
                0,
                0,
                {
                    "amount": 50,
                    "name": fields.Datetime.to_string(fields.Datetime.now()),
                    "payment_method_id": self.e2e_cash_payment_method.id,
                },
            )
        )
        with self.assertRaisesRegex(UserError, "Registra la propina en una venta nueva"):
            self.env["pos.order"].sync_from_ui([changed])

    def test_timbro_register_refuses_tip_after_payment(self):
        with self.assertRaises(ValidationError):
            self.config.set_tip_after_payment = True

    def test_pos_invoice_posts_and_waits_in_the_outbox_without_numbering_readiness(self):
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_fiscal_readiness_state": "not_ready",
            }
        )
        self.assertFalse(self.company.sudo().timbro_numbering_readiness_ids)
        session = self._open_session()
        self.pos_session = session
        self.currency = session.currency_id
        self.pricelist = self.config.pricelist_id
        with patch.object(type(self.company), "_timbro_refresh_readiness") as refresh:
            result = self.env["pos.order"].sync_from_ui([self._ui_order_data("timbro-e2e-unready")])
        refresh.assert_not_called()
        order = self.env["pos.order"].browse(result["pos.order"][0]["id"])
        self.assertEqual(order.account_move.state, "posted")
        self.assertEqual(order.account_move.timbro_operation_status, "queued")
        self.assertEqual(
            self.env["l10n_do_timbro.outbox"].sudo().search_count([("move_id", "=", order.account_move.id)]), 1
        )

    def test_receipt_shows_the_pending_invoice_on_a_paid_ticket(self):
        self.pos_session = self._open_session()
        self.currency = self.pos_session.currency_id
        self.pricelist = self.config.pricelist_id
        result = self.env["pos.order"].sync_from_ui([self._ui_order_data("timbro-receipt-0001")])
        order = self.env["pos.order"].browse(result["pos.order"][0]["id"])
        html = str(order.order_receipt_generate_html())
        self.assertIn("Electronic invoice pending", html)
        self.assertNotIn("Escanea para pagar esta cuenta", html)

    def test_reserved_bill_prints_the_checkout_qr_without_a_fiscal_line(self):
        order, _line = self._draft_checkout_order()
        self.env["pos_timbro.checkout_attempt"].create(
            {
                "order_id": order.id,
                "environment": "test",
                "state": "collecting",
                "checkout_url": "https://checkout.timbro.example/pay/receipt-test",
                "source_id": "odoo:company:1:pos.order:receipt-test",
                "source_version": "checkout-receipt-test",
                "source_hash": "b" * 64,
                "request_json": {"sale": {"reference": "ORDER-RECEIPT-1"}},
                "sale_json": {"reference": "ORDER-RECEIPT-1"},
                "amount": order.amount_total,
                "idempotency_key": "checkout-receipt-test-key",
            }
        )
        data = order.order_receipt_generate_data()
        self.assertTrue(data["extra_data"]["timbro_checkout_qr"].startswith("data:image/png;base64,"))
        html = str(order.order_receipt_generate_html())
        self.assertIn("Escanea para pagar esta cuenta", html)
        self.assertNotIn("Factura electrónica", html)

    def test_client_config_cannot_override_session_authority(self):
        session = self._open_session()
        with self.assertRaises(ValidationError):
            self.env["pos.order"]._timbro_prepare_order(
                {
                    "session_id": session.id,
                    "config_id": session.config_id.id + 999,
                }
            )

    def test_checkout_snapshot_preserves_discount_product_and_opaque_source_version(self):
        self.product.product_tmpl_id.write(
            {
                "public_description": "<p>Café dominicano de origen</p>",
                "timbro_checkout_image_url": "https://cdn.example.test/products/cafe.png",
            }
        )
        self.product.default_code = "CAFE-001"
        order, line = self._draft_checkout_order(discount=10)

        snapshot = order._timbro_checkout_snapshot("checkout-opaque-version")

        self.assertEqual(snapshot["source"]["version"], "checkout-opaque-version")
        self.assertIn(
            "odoo:{}:".format(self.env["ir.config_parameter"].sudo().get_str("database.uuid")),
            snapshot["source"]["id"],
        )
        self.assertIn(f"company:{self.company.id}", snapshot["source"]["id"])
        self.assertIn(order.uuid, snapshot["source"]["id"])
        self.assertNotIn(fields.Datetime.to_string(order.write_date), snapshot["source"]["version"])
        self.assertEqual(snapshot["items"][0]["id"], f"odoo-pos-line:{line.uuid}")
        self.assertEqual(snapshot["items"][0]["unit_price"], "90.0000")
        self.assertEqual(snapshot["items"][0]["product"]["sku"], "CAFE-001")
        self.assertEqual(snapshot["items"][0]["product"]["description"], "Café dominicano de origen")
        self.assertEqual(
            snapshot["items"][0]["product"]["image_url"],
            "https://cdn.example.test/products/cafe.png",
        )
        self.assertEqual(
            snapshot["totals"],
            {
                "net": "90.00",
                "tax": "16.20",
                "legal_tip": "0.00",
                "non_billable": "0.00",
                "total": "106.20",
            },
        )

    def test_checkout_snapshot_rejects_lossy_quantity_precision(self):
        self.env.ref("uom.decimal_product_uom").digits = 3
        order, _line = self._draft_checkout_order(qty=1.001)

        with self.assertRaisesRegex(UserError, "más de 2 decimales"):
            order._timbro_checkout_snapshot("checkout-lossy-quantity")

    def test_checkout_snapshot_rejects_lossy_unit_price_precision(self):
        order, _line = self._draft_checkout_order(price_unit=100.00001)

        with self.assertRaisesRegex(UserError, "más de 4 decimales"):
            order._timbro_checkout_snapshot("checkout-lossy-unit-price")

    def test_checkout_snapshot_accepts_binary_float_noise(self):
        order, _line = self._draft_checkout_order(price_unit=0.1 + 0.2)

        snapshot = order._timbro_checkout_snapshot("checkout-float-noise")

        self.assertEqual(snapshot["items"][0]["unit_price"], "0.3000")

    def test_checkout_snapshot_refuses_a_copied_database(self):
        order, _line = self._draft_checkout_order()
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_database_uuid": "00000000-0000-4000-8000-000000000000",
            }
        )

        with self.assertRaisesRegex(UserError, "Esta base de datos es una copia"):
            order._timbro_checkout_snapshot("checkout-after-neutralization")

    def test_checkout_reservation_rejects_an_existing_odoo_tender(self):
        order, _line = self._draft_checkout_order()
        self.env["pos.payment"].create(
            {
                "pos_order_id": order.id,
                "amount": 10,
                "payment_method_id": self.e2e_cash_payment_method.id,
            }
        )
        with self.assertRaisesRegex(UserError, "ya tiene pagos"):
            self.env["pos_timbro.checkout_attempt"]._create_for_order(order)

    def test_new_checkout_collection_requires_fiscal_readiness(self):
        order, _line = self._draft_checkout_order()
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_fiscal_readiness_state": "action_required",
            }
        )
        with self.assertRaises(UserError):
            order.action_timbro_checkout_reserve()
        self.assertFalse(
            self.env["pos_timbro.checkout_attempt"].search(
                [
                    ("order_id", "=", order.id),
                ]
            )
        )
        self.assertFalse(order.payment_ids)
        self.assertFalse(order.account_move)

    def test_new_checkout_collection_requires_the_selected_numbering_type(self):
        order, _line = self._draft_checkout_order()
        self.company.sudo().timbro_numbering_readiness_ids.with_context(
            l10n_do_timbro_readiness_internal=True,
        ).unlink()
        with self.assertRaisesRegex(UserError, "E32"):
            order.action_timbro_checkout_reserve()
        self.assertFalse(order.checkout_attempt_id)

    def test_readiness_check_refuses_an_unknown_document_type(self):
        with self.assertRaises(UserError):
            self.config.check_timbro_sale_readiness("99")

    def test_cashier_can_check_readiness_without_accounting_access(self):
        order, _line = self._draft_checkout_order()
        cashier = (
            self.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Readiness cashier",
                    "login": "readiness-cashier",
                    "company_id": self.company.id,
                    "company_ids": [(6, 0, self.company.ids)],
                    "group_ids": [(6, 0, self.env.ref("point_of_sale.group_pos_user").ids)],
                }
            )
        )
        self.assertTrue(order.config_id.with_user(cashier).check_timbro_sale_readiness("32"))

    def test_cashier_context_cannot_override_active_checkout(self):
        order, line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        cashier = (
            self.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Checkout cashier",
                    "login": "checkout-context-cashier",
                    "company_id": self.company.id,
                    "company_ids": [(6, 0, self.company.ids)],
                    "group_ids": [(6, 0, self.env.ref("point_of_sale.group_pos_user").ids)],
                }
            )
        )
        payment_values = {
            "pos_order_id": order.id,
            "payment_method_id": self.config.checkout_payment_method_id.id,
            "amount": order.amount_total,
        }
        payment = self.env["pos.payment"].sudo().with_context(timbro_checkout_internal=True).create(payment_values)
        Order = order.with_user(cashier).with_context(timbro_checkout_internal=True)
        Line = line.with_user(cashier).with_context(timbro_checkout_internal=True)
        Payment = payment.with_user(cashier).with_context(timbro_checkout_internal=True)
        operations = (
            lambda: Order.write({"to_invoice": True}),
            lambda: Line.write({"qty": 2}),
            lambda: Line.create({"order_id": order.id, "product_id": self.product.id, "qty": 1}),
            lambda: Line.with_context(default_order_id=order.id).create({"product_id": self.product.id, "qty": 1}),
            lambda: Payment.create(payment_values),
            lambda: Payment.with_context(default_pos_order_id=order.id).create(
                {"payment_method_id": self.config.checkout_payment_method_id.id, "amount": 1}
            ),
            lambda: Payment.write({"amount": 1}),
            Payment.unlink,
        )
        for operation in operations:
            with (
                self.subTest(operation=operation),
                self.assertRaisesRegex(UserError, "Checkout"),
                self.env.cr.savepoint(),
            ):
                operation()
        self.assertEqual(line.qty, 1)
        self.assertEqual(payment.amount, order.amount_total)
        self.assertFalse(order.to_invoice)
        self.assertTrue(attempt.locked)

    def test_other_company_cashier_cannot_check_register_readiness(self):
        other_company = self.env["res.company"].create({"name": "Other readiness company"})
        cashier = (
            self.env["res.users"]
            .with_context(no_reset_password=True)
            .create(
                {
                    "name": "Other readiness cashier",
                    "login": "other-readiness-cashier",
                    "company_id": other_company.id,
                    "company_ids": [(6, 0, other_company.ids)],
                    "group_ids": [(6, 0, self.env.ref("point_of_sale.group_pos_user").ids)],
                }
            )
        )
        with self.assertRaises(AccessError):
            self.config.with_user(cashier).check_timbro_sale_readiness("32")

    def test_checkout_only_offers_ready_invoice_types(self):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        self.assertEqual(attempt.request_json["invoicing"]["allowedTypes"], ["consumer"])

    def test_existing_checkout_attempt_resumes_after_readiness_is_lost(self):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_fiscal_readiness_state": "action_required",
            }
        )
        projection = order.action_timbro_checkout_reserve()
        self.assertEqual(projection["attemptId"], attempt.id)
        self.assertEqual(
            self.env["pos_timbro.checkout_attempt"].search_count(
                [
                    ("order_id", "=", order.id),
                ]
            ),
            1,
        )

    def test_readiness_loss_before_payment_creation_does_not_create_a_payment(self):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "timbro_fiscal_readiness_state": "action_required",
            }
        )
        client = TimbroPaymentsClient("https://api.timbro.example", "fixture-only")
        with (
            patch.object(type(attempt), "_client", return_value=client),
            patch.object(TimbroPaymentsClient, "list_payments", return_value={"data": []}),
            patch.object(TimbroPaymentsClient, "create_payment") as create_payment,
        ):
            projection = attempt.action_process()
        create_payment.assert_not_called()
        self.assertEqual(projection["state"], "failed")
        self.assertIn("E32", projection["message"])
        self.assertFalse(order.payment_ids)

    def test_unexpected_checkout_error_propagates_to_the_framework(self):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        with patch.object(type(attempt), "_client", side_effect=RuntimeError("unexpected defect")):
            with self.assertRaisesRegex(RuntimeError, "unexpected defect"):
                attempt.action_process()

    def test_scheduled_checkout_workers_are_not_callable_over_rpc(self):
        scheduled_workers = (
            ("pos_timbro.checkout_attempt", "cron_recover", "ir_cron_timbro_checkout_recovery", 50),
            ("pos_timbro.checkout_refund", "cron_recover", "ir_cron_timbro_checkout_refund_recovery", 50),
            ("pos_timbro.fiscal_reference_outbox", "cron_drain", "ir_cron_timbro_checkout_fiscal_reference", 20),
        )
        for model_name, method_name, cron_id, limit in scheduled_workers:
            with self.subTest(model=model_name, method=method_name):
                worker = self.env[model_name]
                with self.assertRaisesRegex(AccessError, "cannot be called remotely"):
                    get_public_method(worker, method_name)
                with patch.object(type(worker), method_name) as scheduled_call:
                    self.env.ref(f"pos_timbro.{cron_id}").sudo().ir_actions_server_id.run()
                scheduled_call.assert_called_once_with(limit)
        self.assertTrue(callable(get_public_method(self.config, "check_timbro_sale_readiness")))

    def test_recovery_worker_rolls_back_an_unexpected_checkout_error(self):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        with (
            patch.object(type(attempt), "_client", side_effect=RuntimeError("unexpected defect")),
            patch("odoo.addons.pos_timbro.models.checkout_attempt._logger.exception"),
        ):
            self.env["pos_timbro.checkout_attempt"].cron_recover()
        self.assertEqual(attempt.state, "reserved")
        self.assertFalse(attempt.lease_until)
        self.assertFalse(attempt.payment_id)

    def test_timbro_register_requires_a_sales_invoice_journal(self):
        with self.assertRaisesRegex(ValidationError, "invoice|facturas"):
            self.config.journal_id = self.e2e_cash_journal

    def test_timbro_register_requires_a_sales_closing_journal(self):
        with self.assertRaisesRegex(ValidationError, "closing|cierre"):
            self.config.closing_journal_id = self.e2e_cash_journal

    def test_checkout_tender_cannot_be_submitted_as_an_ordinary_sale_payment(self):
        method = self._enable_checkout()
        session = self._open_session()
        self.pos_session = session
        self.currency = session.currency_id
        self.pricelist = self.config.pricelist_id
        order_data = self._ui_order_data("checkout-tender-forgery-001")
        order_data["payment_ids"][0][2]["payment_method_id"] = method.id
        with self.assertRaisesRegex(ValidationError, "conciliación del servidor"):
            self.env["pos.order"].sync_from_ui([order_data])

    def test_checkout_process_requires_a_durable_reservation(self):
        order, _line = self._draft_checkout_order()
        with self.assertRaisesRegex(UserError, "Reserve esta cuenta"):
            order.action_timbro_checkout_process()

    def test_retry_migrates_a_persisted_legacy_request_before_posting(self):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        flattened = dict(attempt.request_json)
        sale = attempt.sale_json
        old_request = {
            "source": flattened["source"],
            "sale": sale,
            "invoicing": flattened["invoicing"],
            "serviceLabel": flattened["serviceLabel"],
            "checkoutDisplay": flattened["checkoutDisplay"],
            "checkoutPreferences": flattened["checkoutPreferences"],
        }
        attempt.write({"request_json": old_request})
        source_hash = attempt.source_hash
        idempotency_key = attempt.idempotency_key
        amount_value = format(Decimal(str(attempt.amount)), f".{self.dop.decimal_places}f")
        payment = {
            "id": "payment_after_legacy_command_migration",
            "object": "payment",
            "status": "requires_customer_action",
            "source": flattened["source"],
            "sale": sale,
            "saleReference": flattened["saleReference"],
            "amount": {"currency": self.dop.name, "value": amount_value},
            "voluntaryTip": {"currency": self.dop.name, "value": "0.00"},
            "totalAmount": {"currency": self.dop.name, "value": amount_value},
            "checkout": {
                "url": "https://checkout.timbro.example/pay/legacy-command-migration",
                "expiresAt": "2026-09-27T12:00:00Z",
            },
        }

        class FakeClient:
            def __init__(self):
                self.created = None

            def list_payments(self, **_kwargs):
                return {"data": []}

            def create_payment(self, request, key):
                self.created = (request, key)
                return payment

            def get_payment(self, _payment_id):
                return payment

        client = FakeClient()
        with (
            patch.object(type(attempt), "_client", return_value=client),
            patch.object(type(order.config_id), "check_timbro_sale_readiness", return_value=True),
        ):
            attempt.action_process()

        request, key = client.created
        self.assertEqual(key, idempotency_key)
        self.assertEqual(request["paymentReference"], flattened["paymentReference"])
        self.assertEqual(request["saleReference"], sale["reference"])
        self.assertNotIn("sale", request)
        self.assertEqual(attempt.sale_json, sale)
        self.assertEqual(attempt.source_hash, source_hash)
        self.assertEqual(attempt.request_json, request)
        self.assertEqual(attempt.state, "collecting")

    def test_checkout_retry_recovers_the_same_payment_after_an_uncertain_create(self):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        old_request = dict(attempt.request_json)
        old_request["reference"] = old_request.pop("paymentReference")
        attempt.with_context(timbro_checkout_internal=True).write({"request_json": old_request})
        source = {"id": attempt.source_id, "version": attempt.source_version}
        amount_minor_units = int(Decimal(str(attempt.amount)) * (Decimal(10) ** self.dop.decimal_places))
        payment = {
            "id": "payment_recovered_after_timeout",
            "object": "payment",
            "status": "requires_customer_action",
            "source": source,
            "sale": attempt.sale_json,
            "amount": {"currency": self.dop.name, "value": format(Decimal(amount_minor_units) / 100, ".2f")},
            "voluntaryTip": {"currency": self.dop.name, "value": "0.00"},
            "totalAmount": {"currency": self.dop.name, "value": format(Decimal(amount_minor_units) / 100, ".2f")},
            "checkout": {
                "url": "https://checkout.timbro.example/pay/recovered-after-timeout",
                "expiresAt": "2026-09-27T12:00:00Z",
            },
        }

        class FakeClient:
            def __init__(self):
                self.list_calls = []
                self.create_calls = []
                self.get_calls = []
                self.remote_payment = None

            def list_payments(self, *, cursor=None, sale_reference=None, limit=20):
                self.list_calls.append((cursor, sale_reference, limit))
                if self.remote_payment is None:
                    return {"data": []}
                return {
                    "data": [
                        {
                            "id": "payment_from_an_older_order_version",
                            "source": {"id": source["id"], "version": "older-version"},
                        },
                        {"id": self.remote_payment["id"], "source": self.remote_payment["source"]},
                    ]
                }

            def create_payment(self, request, idempotency_key):
                self.create_calls.append((request, idempotency_key))
                self.remote_payment = payment
                raise TimeoutError("The create response was lost after Checkout accepted it")

            def get_payment(self, payment_id):
                self.get_calls.append(payment_id)
                return self.remote_payment

        client = FakeClient()
        with patch.object(type(attempt), "_client", return_value=client):
            attempt.action_process()
            attempt.invalidate_recordset()
            self.assertEqual(attempt.state, "failed")
            self.assertFalse(attempt.payment_id)
            self.assertFalse(attempt.checkout_url)

            self.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
                {
                    "timbro_fiscal_readiness_state": "action_required",
                }
            )

            attempt.action_process()

        attempt.invalidate_recordset()
        self.assertEqual(len(client.create_calls), 1)
        sent_request = client.create_calls[0][0]
        self.assertEqual(sent_request["paymentReference"], old_request["reference"])
        self.assertNotIn("reference", sent_request)
        self.assertEqual(
            client.list_calls,
            [
                (None, attempt.sale_json["reference"], 50),
                (None, attempt.sale_json["reference"], 50),
            ],
        )
        self.assertEqual(client.get_calls, [payment["id"]])
        self.assertEqual(attempt.payment_id, payment["id"])
        self.assertEqual(attempt.checkout_url, payment["checkout"]["url"])
        self.assertEqual(
            attempt.payment_projection["checkoutUrlExpiresAt"],
            payment["checkout"]["expiresAt"],
        )
        self.assertEqual(attempt.state, "collecting")
        self.assertIn("paymentReference", attempt.request_json)
        self.assertNotIn("reference", attempt.request_json)
        self.assertFalse(attempt.last_error_code)
        self.assertEqual(attempt._safe_projection()["message"], attempt._state_message())

    def test_checkout_reopens_the_stored_customer_action_payment_without_creating_another(self):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        checkout_url = "https://checkout.timbro.example/pay/reopened-collection"
        payment = {
            "id": "payment_reopened_collection",
            "object": "payment",
            "status": "requires_customer_action",
            "source": {"id": attempt.source_id, "version": attempt.source_version},
            "sale": attempt.sale_json,
            "amount": {
                "currency": self.dop.name,
                "value": format(Decimal(str(attempt.amount)), f".{self.dop.decimal_places}f"),
            },
            "voluntaryTip": {"currency": self.dop.name, "value": "0.00"},
            "totalAmount": {
                "currency": self.dop.name,
                "value": format(Decimal(str(attempt.amount)), f".{self.dop.decimal_places}f"),
            },
            "checkout": {
                "url": checkout_url,
                "expiresAt": "2026-09-27T12:00:00Z",
            },
        }
        attempt.with_context(timbro_checkout_internal=True).write(
            {
                "state": "collecting",
                "payment_status": "requires_customer_action",
                "payment_id": payment["id"],
                "checkout_url": checkout_url,
                "locked": True,
            }
        )

        class FakeClient:
            def __init__(self):
                self.get_calls = []
                self.create_calls = []

            def get_payment(self, payment_id):
                self.get_calls.append(payment_id)
                return payment

            def create_payment(self, _request, _idempotency_key):
                self.create_calls.append(_idempotency_key)
                raise AssertionError("a stored Checkout payment must be reconciled, not recreated")

        client = FakeClient()
        with patch.object(type(attempt), "_client", return_value=client):
            projection = order.action_timbro_checkout_process()

        attempt.invalidate_recordset()
        self.assertEqual(projection["attemptId"], attempt.id)
        self.assertEqual(projection["state"], "collecting")
        self.assertEqual(projection["paymentStatus"], "requires_customer_action")
        self.assertEqual(projection["checkoutUrl"], checkout_url)
        self.assertEqual(attempt.payment_id, payment["id"])
        self.assertEqual(client.get_calls, [payment["id"]])
        self.assertEqual(client.create_calls, [])
        self.assertEqual(
            self.env["pos_timbro.checkout_attempt"].search_count([("order_id", "=", order.id)]),
            1,
        )

    def test_checkout_decline_allows_same_order_reuse_then_cancel_without_fiscal_emission(self):
        order, _line = self._draft_checkout_order()
        Attempt = self.env["pos_timbro.checkout_attempt"]
        declined = Attempt._create_for_order(order)
        declined.with_context(timbro_checkout_internal=True).write(
            {
                "state": "declined",
                "payment_status": "declined",
                "payment_id": "payment_declined_before_reuse",
                "locked": False,
            }
        )

        attempt = Attempt._create_for_order(order)
        self.assertNotEqual(attempt, declined)
        amount_minor_units = int(Decimal(str(attempt.amount)) * (Decimal(10) ** self.dop.decimal_places))
        payment = {
            "id": "payment_reused_order_cancel",
            "object": "payment",
            "status": "canceled",
            "source": {"id": attempt.source_id, "version": attempt.source_version},
            "sale": attempt.sale_json,
            "amount": {"currency": self.dop.name, "value": format(Decimal(amount_minor_units) / 100, ".2f")},
            "voluntaryTip": {"currency": self.dop.name, "value": "0.00"},
            "totalAmount": {"currency": self.dop.name, "value": format(Decimal(amount_minor_units) / 100, ".2f")},
        }
        attempt.with_context(timbro_checkout_internal=True).write(
            {
                "state": "collecting",
                "payment_status": "requires_customer_action",
                "payment_id": payment["id"],
                "checkout_url": "https://checkout.timbro.example/pay/reused-order-cancel",
                "locked": True,
            }
        )

        class FakeTransport:
            allow_http_for_tests = False

            def __init__(self):
                self.calls = []
                self.responses = [
                    TimbroResponse(202, {"object": "payment", "id": payment["id"], "status": "releasing"}),
                    TimbroResponse(200, payment),
                ]

            def request(self, method, url, headers, body):
                self.calls.append((method, url, headers, body))
                return self.responses.pop(0)

        transport = FakeTransport()
        client = TimbroPaymentsClient("https://api.timbro.example", "merchant-test-secret", transport)
        with patch.object(type(attempt), "_client", return_value=client):
            projection = attempt.action_cancel()

        attempt.invalidate_recordset()
        order.invalidate_recordset()
        self.assertEqual(projection["attemptId"], attempt.id)
        self.assertEqual(projection["state"], "canceled")
        self.assertFalse(projection["isLocked"])
        self.assertEqual(attempt.payment_id, payment["id"])
        self.assertEqual(len(transport.calls), 2)
        cancel_method, cancel_url, cancel_headers, cancel_body = transport.calls[0]
        self.assertEqual(
            (cancel_method, cancel_url),
            ("POST", f"https://api.timbro.example/v1/payments/{payment['id']}/cancel"),
        )
        self.assertEqual(cancel_headers["Idempotency-Key"], f"{attempt.idempotency_key}-cancel")
        self.assertIsNone(cancel_body)
        self.assertNotIn("Content-Type", cancel_headers)
        self.assertEqual(
            (transport.calls[1][0], transport.calls[1][1]),
            ("GET", f"https://api.timbro.example/v1/payments/{payment['id']}"),
        )
        self.assertEqual(attempt.state, "canceled")
        self.assertEqual(declined.state, "declined")
        self.assertEqual(
            Attempt.search_count([("order_id", "=", order.id)]),
            2,
        )
        self.assertEqual(order.state, "draft")
        self.assertFalse(order.account_move)
        self.assertFalse(order.payment_ids)

    def _fiscal_reference_row(self):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "company_id": self.company.id,
                "currency_id": self.dop.id,
                "journal_id": self.sale_journal.id,
                "partner_id": self.anonymous.id,
                "l10n_latam_document_type_id": self.env.ref("l10n_do.ecf_32").id,
            }
        )
        from ..models.fiscal_reference_contract import build_fiscal_reference_request, canonical_sale_sha256

        accepted_at = "2026-09-11T15:30:00Z"
        operation_id = f"operation-{move.id}"
        e_ncf = f"E3200000{move.id:04d}"
        request = build_fiscal_reference_request(
            revision=1,
            operation_id=operation_id,
            e_ncf=e_ncf,
            accepted_at=accepted_at,
        )
        row = (
            self.env["pos_timbro.fiscal_reference_outbox"]
            .sudo()
            .with_context(
                pos_timbro_internal_callback=True,
            )
            .create(
                {
                    "company_id": self.company.id,
                    "config_id": self.config.id,
                    "move_id": move.id,
                    "attempt_id": attempt.id,
                    "payment_id": "payment_test_1",
                    "source_id": attempt.source_id,
                    "source_version": attempt.source_version,
                    "sale_json": attempt.sale_json,
                    "sale_hash": canonical_sale_sha256(attempt.sale_json),
                    "currency": self.dop.name,
                    "amount_minor_units": int(attempt.amount * 100),
                    "fiscal_document_revision": 1,
                    "timbro_operation_id": operation_id,
                    "e_ncf": e_ncf,
                    "accepted_at": accepted_at,
                    "request_json": request,
                    "idempotency_key": f"callback-{move.id}",
                    "state": "processing",
                    "lease_token": f"lease-{move.id}",
                }
            )
        )
        return row, {
            "object": "payment",
            "id": "payment_test_1",
            "status": "succeeded",
            "source": {"id": attempt.source_id, "version": attempt.source_version},
            "sale": attempt.sale_json,
            "amount": {"currency": self.dop.name, "value": format(Decimal(str(attempt.amount)), ".2f")},
            "fiscalDocument": {
                "revision": 1,
                "status": "accepted",
                "externalReference": {
                    "provider": "timbro",
                    "fiscalDocumentId": operation_id,
                    "eNcf": e_ncf,
                    "acceptedAt": accepted_at,
                },
            },
        }

    def test_fiscal_callback_worker_reports_progress_before_and_after_delivery(self):
        row, _response = self._fiscal_reference_row()
        row.with_context(pos_timbro_internal_callback=True).write(
            {
                "state": "pending",
                "lease_token": False,
                "lease_until": False,
            }
        )
        self.env.flush_all()
        events = []

        def commit_progress(_cron, processed=0):
            events.append(processed)
            return 0 if processed else float("inf")

        def deliver(claimed):
            claimed.invalidate_recordset()
            self.assertEqual(claimed, row)
            self.assertEqual(claimed.state, "processing")
            self.assertTrue(claimed.lease_token)
            events.append("delivery")

        with (
            patch.object(type(self.env["ir.cron"]), "_commit_progress", autospec=True, side_effect=commit_progress),
            patch.object(type(row), "_process_claimed", autospec=True, side_effect=deliver),
        ):
            self.env["pos_timbro.fiscal_reference_outbox"].cron_drain(2)
        self.assertEqual(events, [0, "delivery", 1])

    def test_fiscal_reference_delivery_is_leased_and_identity_checked(self):
        row, response = self._fiscal_reference_row()

        class FakeClient:
            def __init__(self):
                self.calls = []

            def attach_fiscal_document(self, payment_id, request, idempotency_key):
                self.calls.append((payment_id, request, idempotency_key))
                return response

        client = FakeClient()
        with patch.object(type(row), "_client", autospec=True, return_value=client):
            row._process_claimed()
        row.invalidate_recordset()
        self.assertEqual(row.state, "succeeded")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][1]["timbroFiscalDocumentId"], row.timbro_operation_id)

    def test_fiscal_reference_identity_mismatch_is_blocked_and_retry_safe(self):
        row, response = self._fiscal_reference_row()
        response["amount"]["value"] = format(Decimal(response["amount"]["value"]) + Decimal("0.01"), ".2f")

        class FakeClient:
            def attach_fiscal_document(self, payment_id, request, idempotency_key):
                return response

        with patch.object(type(row), "_client", autospec=True, return_value=FakeClient()):
            row._process_claimed()
        row.invalidate_recordset()
        self.assertEqual(row.state, "blocked")
        self.assertEqual(row.last_error_code, "checkout_payment_amount_conflict")

    def test_only_one_active_checkout_attempt_can_reserve_an_order(self):
        order, _line = self._draft_checkout_order()
        Attempt = self.env["pos_timbro.checkout_attempt"]
        first = Attempt._create_for_order(order)
        self.assertEqual(Attempt._create_for_order(order), first)
        values = {
            field: first[field]
            for field in (
                "environment",
                "source_id",
                "source_version",
                "source_hash",
                "request_json",
                "sale_json",
                "amount",
            )
        }
        values.update({"order_id": order.id, "idempotency_key": first.idempotency_key + "-second"})
        with self.assertRaises(IntegrityError), self.env.cr.savepoint():
            Attempt.create(values)
        first.write({"state": "canceled", "locked": False})
        second = Attempt._create_for_order(order)
        self.assertNotEqual(first, second)
        self.assertTrue(first.exists())
        self.assertEqual(first.state, "canceled")

    def test_checkout_invoice_source_flows_to_one_fiscal_reference_callback(self):
        order, _line = self._draft_checkout_order()
        order.with_context(timbro_checkout_internal=True).write({"to_invoice": True})
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        recipient = {
            "revision": 4,
            "type": "consumer",
            "buyer": None,
            "governmentEligibility": None,
        }
        normalized = {
            "status": "succeeded",
            "fiscalRecipient": recipient,
            "voluntaryTip": {"minorUnits": 0},
            "allocations": [
                {
                    "id": "checkout-allocation-e2e",
                    "amount": {"currency": self.dop.name, "minorUnits": 11800},
                    "paymentMethodSummary": {"kind": "card"},
                }
            ],
        }
        attempt.with_context(timbro_checkout_internal=True).write(
            {
                "payment_id": "payment-e2e",
                "payment_status": "succeeded",
                "payment_projection": normalized,
                "state": "reconciling",
                "locked": True,
            }
        )
        attempt.invalidate_recordset()
        order.invalidate_recordset()
        attempt._apply_succeeded(normalized)
        attempt.with_context(timbro_checkout_internal=True).write(
            {
                "state": "succeeded",
                "locked": False,
            }
        )
        order.invalidate_recordset()
        move = order.account_move
        self.assertTrue(move)
        self.assertEqual(move.timbro_source_id, attempt.source_id)
        self.assertEqual(move.timbro_source_version, attempt.source_version)
        fiscal_row = self.env["l10n_do_timbro.outbox"].sudo().search([("move_id", "=", move.id)], limit=1)
        self.assertTrue(fiscal_row)

        projection = {
            "id": "operation-checkout-e2e",
            "accepted_at": "2026-09-11T15:30:00Z",
            "outcome": {
                "outcome": "accepted",
                "terminality": "terminal",
                "fiscal_identity": {"fiscal_number": "E320000000004"},
            },
            "latest_event": {
                "event_id": "00000000-0000-0000-0000-000000000004",
                "sequence": "7",
                "occurred_at": "2026-09-11T15:30:00Z",
            },
            "signed_document": {"status": "not_applicable"},
            "printed_representation": {"status": "not_applicable"},
            "diagnostics": [],
        }

        pending_projection = deepcopy(projection)
        pending_projection["outcome"]["terminality"] = "pending"
        fiscal_row.with_context(timbro_internal_outbox=True)._apply_projection(pending_projection)
        self.assertEqual(
            self.env["pos_timbro.fiscal_reference_outbox"]
            .sudo()
            .search_count(
                [
                    ("move_id", "=", move.id),
                ]
            ),
            0,
        )

        class FakeClient:
            def issue(self, payload):
                return projection

            def get(self, operation_id):
                if operation_id != "operation-checkout-e2e":
                    raise AssertionError(operation_id)
                return projection

        fiscal_row.sudo().with_context(timbro_internal_outbox=True).write(
            {
                "state": "processing",
                "lease_token": "fiscal-e2e-lease",
            }
        )
        with patch.object(type(fiscal_row), "_client", return_value=FakeClient()):
            fiscal_row._process_claimed()
        callback = (
            self.env["pos_timbro.fiscal_reference_outbox"]
            .sudo()
            .search(
                [
                    ("move_id", "=", move.id),
                ]
            )
        )
        self.assertEqual(len(callback), 1)
        self.assertEqual(callback.fiscal_document_revision, 4)
        self.assertEqual(callback.accepted_at, projection["accepted_at"])
        self.assertEqual(move.timbro_accepted_at, projection["accepted_at"])

        # A repeated accepted projection is harmless and cannot create a
        # second durable callback for the same immutable operation.
        fiscal_row.with_context(timbro_internal_outbox=True)._apply_projection(projection)
        self.assertEqual(
            self.env["pos_timbro.fiscal_reference_outbox"]
            .sudo()
            .search_count(
                [
                    ("move_id", "=", move.id),
                ]
            ),
            1,
        )

    def test_checkout_voluntary_tip_with_cents_is_reconciled_and_queued(self):
        tip_product = self.env["product.product"].create(
            {
                "name": "Propina voluntaria con centavos",
                "available_in_pos": True,
                "sale_ok": True,
                "company_id": self.company.id,
                "taxes_id": [(6, 0, [])],
                "supplier_taxes_id": [(6, 0, [])],
            }
        )
        self.config.write({"tip_product_id": tip_product.id})
        order, _line = self._draft_checkout_order()
        self.config.write({"checkout_allow_tips": True})
        order.with_context(timbro_checkout_internal=True).write({"to_invoice": True})
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        normalized = {
            "status": "succeeded",
            "fiscalRecipient": {"revision": 1, "type": "consumer", "buyer": None, "governmentEligibility": None},
            "voluntaryTip": {"minorUnits": 1033},
            "allocations": [
                {
                    "id": "checkout-allocation-cent-tip",
                    "amount": {"currency": self.dop.name, "minorUnits": 12833},
                    "paymentMethodSummary": {"kind": "card"},
                }
            ],
        }
        attempt.with_context(timbro_checkout_internal=True).write(
            {
                "payment_id": "payment_checkout_cent_tip",
                "payment_status": "succeeded",
                "payment_projection": normalized,
                "state": "reconciling",
                "locked": True,
            }
        )
        attempt._apply_succeeded(normalized)
        order.invalidate_recordset()
        move = order.account_move
        self.assertEqual(move.state, "posted")
        self.assertAlmostEqual(move.amount_total, 128.33, places=2)
        self.assertEqual(move._timbro_snapshot()["amount_total"], 118.0)
        row = self.env["l10n_do_timbro.outbox"].sudo().search([("move_id", "=", move.id)])
        self.assertEqual(row.state, "pending")
        self.assertEqual(move.timbro_operation_status, "queued")

    def test_checkout_configuration_requires_enabled_method_and_tip_product(self):
        method = self.bank_payment_method.copy(
            default={
                "name": "Checkout fuera del POS",
                "timbro_checkout_dedicated": True,
            }
        )
        with (
            self.assertRaisesRegex(ValidationError, "habilitado en esta configuración"),
            self.env.cr.savepoint(),
        ):
            self.config.write(
                {
                    "checkout_enabled": True,
                    "checkout_api_origin": "https://api.timbro.example",
                    "checkout_merchant_account_id": "merchant_account_test",
                    "checkout_api_credential_env": "TIMBRO_ODOO_TEST_CREDENTIAL",
                    "checkout_payment_method_id": method.id,
                    "checkout_allow_tips": False,
                }
            )
        self._enable_checkout()
        self.config.write({"tip_product_id": False})
        with (
            self.assertRaisesRegex(ValidationError, "producto contable de propina"),
            self.env.cr.savepoint(),
        ):
            self.config.checkout_allow_tips = True

    def test_duplicating_a_pos_config_does_not_copy_checkout_authority(self):
        self._enable_checkout()
        duplicate = self.config.copy({"name": "Timbro POS copia"})
        self.assertFalse(duplicate.checkout_enabled)
        self.assertFalse(duplicate.checkout_api_origin)
        self.assertFalse(duplicate.checkout_merchant_account_id)
        self.assertFalse(duplicate.checkout_api_credential_env)
        self.assertFalse(duplicate.checkout_payment_method_id)

    def test_checkout_rejects_legal_tip_rounding_it_cannot_represent(self):
        legal_tip = self.env["account.tax"].create(
            {
                "name": "POS Timbro propina legal centavos",
                "amount": 10,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": self.company.id,
                "tax_group_id": self.tax_group.id,
                "timbro_additional_tax": "legal_tip",
            }
        )
        taxes = self.tax | legal_tip
        order, _line = self._draft_checkout_order(taxes=taxes, price_unit=0.05)
        computed = taxes.compute_all(0.05, self.dop, 1, product=self.product, partner=self.anonymous)
        self.env["pos.order.line"].create(
            {
                "name": "Segunda línea de centavos",
                "full_product_name": self.product.display_name,
                "product_id": self.product.id,
                "qty": 1,
                "price_unit": 0.05,
                "price_subtotal": computed["total_excluded"],
                "price_subtotal_incl": computed["total_included"],
                "order_id": order.id,
                "tax_ids": [(6, 0, taxes.ids)],
            }
        )
        order._compute_prices()
        with self.assertRaisesRegex(UserError, "redondeo de la propina legal"):
            order._timbro_checkout_snapshot("checkout-rounding-version")

    def test_checkout_snapshot_separates_legal_tip_and_non_billable_payable_money(self):
        legal_tip = self.env["account.tax"].create(
            {
                "name": "POS Timbro propina legal",
                "amount": 10,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": self.company.id,
                "tax_group_id": self.tax_group.id,
                "timbro_additional_tax": "legal_tip",
            }
        )
        order, _line = self._draft_checkout_order(taxes=self.tax | legal_tip, discount=10)
        non_billable = self.env["account.tax"].create(
            {
                "name": "POS Timbro no facturable",
                "amount": 0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": self.company.id,
                "tax_group_id": self.tax_group.id,
                "timbro_tax_treatment": "non_billable",
            }
        )
        computed = non_billable.compute_all(5, self.dop, 1, product=self.product, partner=self.anonymous)
        self.env["pos.order.line"].create(
            {
                "name": "Bolsa no facturable",
                "full_product_name": "Bolsa no facturable",
                "product_id": self.product.id,
                "qty": 1,
                "price_unit": 5,
                "price_subtotal": computed["total_excluded"],
                "price_subtotal_incl": computed["total_included"],
                "order_id": order.id,
                "tax_ids": [(6, 0, non_billable.ids)],
            }
        )
        order._compute_prices()

        snapshot = order._timbro_checkout_snapshot("checkout-totals-version")

        self.assertEqual(
            snapshot["totals"],
            {
                "net": "90.00",
                "tax": "16.20",
                "legal_tip": "9.00",
                "non_billable": "5.00",
                "total": "120.20",
            },
        )
        self.assertEqual(snapshot["items"][1]["tax_kind"], "non_billable")

    def test_checkout_creates_company_scoped_foreign_partner_without_guessing_country(self):
        order, _line = self._draft_checkout_order()
        partner = order._timbro_checkout_partner_for_recipient(
            {
                "type": "consumer",
                "buyer": {
                    "identityKind": "foreign",
                    "foreignId": "PASSPORT-42",
                    "legalName": "Visitor Example",
                    "email": "visitor@example.com",
                    "address": "42 Example Street",
                },
            }
        )
        self.assertEqual(partner.company_id, self.company)
        self.assertFalse(partner.country_id)
        self.assertEqual(partner.vat, "PASSPORT-42")
        self.assertEqual(partner.timbro_fiscal_identity_kind, "foreign")
        order.partner_id = partner
        snapshot = order._timbro_checkout_snapshot("checkout-foreign-version")
        self.assertEqual(snapshot["buyer"]["identity_kind"], "foreign")

    def test_checkout_retained_recipient_is_the_fiscal_snapshot_authority(self):
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "company_id": self.company.id,
                "currency_id": self.dop.id,
                "journal_id": self.sale_journal.id,
                "partner_id": self.anonymous.id,
                "l10n_latam_document_type_id": self.env.ref("l10n_do.ecf_32").id,
                "timbro_checkout_fiscal_recipient": {
                    "revision": 1,
                    "type": "consumer",
                    "buyer": {
                        "identityKind": "foreign",
                        "taxId": None,
                        "foreignId": "PASSPORT-42",
                        "legalName": "Visitor Example",
                    },
                },
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "name": "Coffee",
                            "account_id": self.company_data["default_account_revenue"].id,
                            "quantity": 1,
                            "price_unit": 100,
                            "tax_ids": [(6, 0, self.tax.ids)],
                        },
                    )
                ],
            }
        )
        snapshot = move._timbro_snapshot()
        self.assertEqual(
            snapshot["buyer"],
            {
                "identity_kind": "foreign",
                "foreign_identifier": "PASSPORT-42",
                "legal_name": "Visitor Example",
            },
        )

    def test_checkout_product_image_rejects_local_or_credentialed_urls(self):
        with self.assertRaises(ValidationError):
            self.product.product_tmpl_id.timbro_checkout_image_url = "https://127.0.0.1/private.png"
        with self.assertRaises(ValidationError):
            self.product.product_tmpl_id.timbro_checkout_image_url = "https://user:secret@cdn.example/image.png"

    def _accept_pos_source(self, order):
        outbox = order._timbro_pos_source_outbox()
        operation_id = "123e4567-e89b-12d3-a456-426614174301"
        fiscal_number = "E320000000001"
        accepted_at = "2026-09-30T10:00:00Z"
        outbox.sudo().with_context(timbro_internal_outbox=True).write(
            {
                "operation_id": operation_id,
                "state": "succeeded",
                "completed_at": fields.Datetime.now(),
            }
        )
        order.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_operation_id": operation_id,
                "timbro_operation_status": "accepted",
                "timbro_fiscal_number": fiscal_number,
                "timbro_accepted_at": accepted_at,
                "timbro_signed_document_artifact_id": "signed_xml_pos_original",
            }
        )
        return outbox

    def _refund_order_data(self, original, uuid, *, quantity=1):
        original_line = original.lines.filtered(lambda line: not line.timbro_checkout_tip)[:1]
        self.assertTrue(original_line)
        self.pos_session = original.session_id
        self.currency = original.currency_id
        self.pricelist = original.pricelist_id
        tax_values = original_line.tax_ids_after_fiscal_position.compute_all(
            original_line.price_unit * (1 - original_line.discount / 100),
            currency=original.currency_id,
            quantity=quantity,
            product=original_line.product_id,
            partner=original.partner_id,
        )
        order_data = self._ui_order_data(uuid)
        line_values = order_data["lines"][0][2]
        line_values.update(
            {
                "product_id": original_line.product_id.id,
                "qty": -quantity,
                "price_unit": original_line.price_unit,
                "discount": original_line.discount,
                "tax_ids": [(6, 0, original_line.tax_ids.ids)],
                "price_subtotal": -tax_values["total_excluded"],
                "price_subtotal_incl": -tax_values["total_included"],
                "refunded_orderline_id": original_line.id,
            }
        )
        order_data.update(
            {
                "amount_paid": -tax_values["total_included"],
                "amount_return": 0,
                "amount_tax": -(tax_values["total_included"] - tax_values["total_excluded"]),
                "amount_total": -tax_values["total_included"],
                "date_order": fields.Datetime.to_string(fields.Datetime.now()),
                "fiscal_position_id": original.fiscal_position_id.id,
                "partner_id": original.partner_id.id,
                "session_id": original.session_id.id,
                "is_refund": True,
                "to_invoice": True,
                "timbro_document_code": False,
            }
        )
        order_data["payment_ids"][0][2]["amount"] = -tax_values["total_included"]
        return order_data

    def test_direct_pos_e32_return_retains_one_e34_and_an_accounting_only_credit(self):
        original = self._sync_sale("timbro-direct-refund-original", to_invoice=False)
        self.assertEqual(original.state, "paid")
        self.assertFalse(original.account_move)
        original_source = self._accept_pos_source(original)
        self.assertEqual(original_source.pos_order_id, original)
        self.assertFalse(original_source.move_id)

        draft_refund_data = self._refund_order_data(original, "timbro-direct-refund-draft")
        draft_refund_data.update({"amount_paid": 0, "payment_ids": [], "state": "draft", "to_invoice": False})
        draft_result = self.env["pos.order"].sync_from_ui([deepcopy(draft_refund_data)])
        draft_values = next(
            values for values in draft_result["pos.order"] if values["uuid"] == draft_refund_data["uuid"]
        )
        draft_refund = self.env["pos.order"].browse(draft_values["id"])
        draft_line = draft_refund.lines.filtered("refunded_orderline_id")
        self.assertEqual(draft_refund.state, "draft")
        self.assertEqual(draft_line.qty, -1)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            draft_line.write({"qty": -2})
        self.assertEqual(draft_line.qty, -1)
        draft_refund.unlink()

        refund_data = self._refund_order_data(original, "timbro-direct-refund-0001")
        result = self.env["pos.order"].sync_from_ui([deepcopy(refund_data)])
        refund_values = next(values for values in result["pos.order"] if values["uuid"] == refund_data["uuid"])
        refund = self.env["pos.order"].browse(refund_values["id"])
        refund.invalidate_recordset()
        self.assertTrue(refund.is_refund)
        self.assertEqual(refund.state, "paid")
        self.assertEqual(refund.timbro_document_code, "34")
        self.assertFalse(original.account_move)
        self.assertEqual(refund.account_move.move_type, "out_refund")
        self.assertEqual(refund.account_move.state, "posted")
        self.assertFalse(refund.account_move.reversed_entry_id)
        self.assertEqual(refund.account_move.timbro_pos_fiscal_origin_id, refund)
        self.assertFalse(refund.account_move.l10n_latam_document_type_id)
        self.assertFalse(refund.account_move.timbro_source_id)

        outbox = self.env["l10n_do_timbro.outbox"].sudo()
        refund_sources = outbox.search([("pos_order_id", "=", refund.id)])
        self.assertEqual(len(refund_sources), 1)
        self.assertFalse(refund_sources.move_id)
        self.assertEqual(
            outbox.search_count([("move_id", "=", refund.account_move.id)]),
            0,
        )
        request = json.loads(refund_sources.payload_json)
        self.assertEqual(request["document"]["kind"], "type34")
        self.assertEqual(request["action"]["kind"], "credit_note")
        self.assertEqual(request["action"]["correction"], "correct_amounts")
        self.assertEqual(request["action"]["affected_fiscal_operation_id"], original.timbro_operation_id)
        self.assertEqual(
            request["action"]["original_source"],
            {"id": original_source.source_id, "version": original_source.source_version},
        )
        self.assertEqual(request["action"]["reason"], refund.name)
        self.assertEqual(refund.amount_total, -118.0)
        self.assertEqual(request["document"]["snapshot"]["currency"], "DOP")
        self.assertEqual(request["document"]["snapshot"]["lines"][0]["quantity"], "1.00")
        self.assertEqual(request["document"]["snapshot"]["lines"][0]["unit_price"], "100.0000")
        self.assertEqual(request["document"]["snapshot"]["lines"][0]["billing_indicator"], "1")

        settled_result = self.env["pos.order"].sync_from_ui([deepcopy(refund_data)])
        refund.invalidate_recordset()
        settled_refund = next(values for values in settled_result["pos.order"] if values["uuid"] == refund_data["uuid"])
        self.assertEqual(settled_refund["id"], refund.id)
        self.assertEqual(refund.account_move.id, refund_sources.pos_order_id.account_move.id)
        self.assertEqual(outbox.search_count([("pos_order_id", "=", refund.id)]), 1)
        self.assertEqual(outbox.search_count([("move_id", "=", refund.account_move.id)]), 0)

        refund.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_operation_id": "123e4567-e89b-12d3-a456-426614174302",
                "timbro_operation_status": "accepted",
                "timbro_fiscal_number": "E340000000001",
                "timbro_accepted_at": "2026-09-30T10:05:00Z",
                "timbro_signed_document_artifact_id": "signed_xml_pos_credit_note",
            }
        )
        self.assertEqual(refund.timbro_fiscal_state, "fiscal_issued")
        self.assertEqual(refund.timbro_receipt_fiscal_number, "E340000000001")

        closing_data = original.session_id.get_closing_control_data()
        cash_method = self.config._get_cash_payment_method()
        original.session_id.close_session_from_ui(
            {cash_method.id: closing_data["default_cash_details"]["payment_amount"]}
        )
        self.assertEqual(original.session_id.state, "closed")
        for move in original.session_id._get_related_account_moves():
            self.assertEqual(move.state, "posted")
            self.assertAlmostEqual(sum(move.line_ids.mapped("balance")), 0, places=2)

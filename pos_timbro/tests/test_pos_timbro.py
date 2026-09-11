"""Community Odoo 19 POS and invoice handoff coverage."""

from copy import deepcopy

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import tagged

from odoo.addons.point_of_sale.tests.common import CommonPosTest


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
        cls.sale_journal = cls.env["account.journal"].search([
            ("type", "=", "sale"), ("company_id", "=", cls.company.id)
        ], limit=1)
        cls.tax_group = cls.env["account.tax.group"].search([
            ("company_id", "=", cls.company.id),
            ("country_id", "=", cls.company.country_id.id),
        ], limit=1)
        if not cls.tax_group:
            cls.tax_group = cls.env["account.tax.group"].create({
                "name": "POS Timbro ITBIS",
                "company_id": cls.company.id,
                "country_id": cls.company.country_id.id,
            })
        cls.tax = cls.env["account.tax"].create({
            "name": "POS Timbro ITBIS 18",
            "amount": 18,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "company_id": cls.company.id,
            "tax_group_id": cls.tax_group.id,
            "timbro_tax_treatment": "itbis_18",
        })
        cls.anonymous = cls.env["res.partner"].create({
            "name": "Consumidor POS sin RNC",
            "company_id": cls.company.id,
        })
        cls.pricelist = cls.env["product.pricelist"].create({
            "name": "Timbro POS DOP",
            "currency_id": cls.dop.id,
        })
        cls.product = cls.env["product.product"].create({
            "name": "Timbro POS good",
            "is_storable": True,
            "available_in_pos": True,
            "list_price": 100,
            "standard_price": 10,
            "company_id": cls.company.id,
            "taxes_id": [(6, 0, cls.tax.ids)],
        })
        cls.company.write({
            "vat": "131793916",
            "timbro_origin": "https://timbro.example",
            "timbro_commercial_name": "Timbro POS issuer",
            "timbro_municipality_code": "010101",
            "timbro_province_code": "010000",
            "timbro_seller_code": "POS",
            "timbro_sales_zone": "ZONE",
            "phone": "809-555-0100",
            "email": "pos@example.com",
            "website": "https://pos.example",
        })
        cls.e2e_cash_journal = cls.company_data["default_journal_cash"].copy(default={
            "name": "Timbro POS Cash",
            "code": "TCSH",
        })
        cls.e2e_cash_payment_method = cls.cash_payment_method.copy(default={
            "name": "Timbro POS Cash",
            "journal_id": cls.e2e_cash_journal.id,
        })
        cls.config = cls.env["pos.config"].create({
            "name": "Timbro POS end-to-end",
            "company_id": cls.company.id,
            "journal_id": cls.sale_journal.id,
            "invoice_journal_id": cls.sale_journal.id,
            "payment_method_ids": [(6, 0, cls.e2e_cash_payment_method.ids)],
            "use_pricelist": True,
            "available_pricelist_ids": [(6, 0, cls.pricelist.ids)],
            "pricelist_id": cls.pricelist.id,
            "timbro_enabled": True,
            "timbro_anonymous_partner_id": cls.anonymous.id,
            "timbro_default_document_code": "32",
        })

    def _open_session(self):
        self.config.open_ui()
        session = self.config.current_session_id
        session.set_opening_control(0, None)
        self.assertEqual(session.state, "opened")
        return session

    def _ui_order_data(self, uuid):
        price_unit = self.pricelist._get_product_price(self.product, 1)
        tax_values = self.tax.compute_all(price_unit, self.currency, 1)
        line = (0, 0, {
            "id": 1,
            "pack_lot_ids": [],
            "price_unit": price_unit,
            "product_id": self.product.id,
            "price_subtotal": tax_values["total_excluded"],
            "price_subtotal_incl": tax_values["total_included"],
            "qty": 1,
            "tax_ids": [(6, 0, self.tax.ids)],
        })
        payment = (0, 0, {
            "amount": tax_values["total_included"],
            "name": fields.Datetime.to_string(fields.Datetime.now()),
            "payment_method_id": self.e2e_cash_payment_method.id,
        })
        return {
            "amount_paid": tax_values["total_included"],
            "amount_return": 0,
            "amount_tax": tax_values["total_included"] - tax_values["total_excluded"],
            "amount_total": tax_values["total_included"],
            "date_order": fields.Datetime.to_string(fields.Datetime.now()),
            "fiscal_position_id": self.config.default_fiscal_position_id.id,
            "pricelist_id": self.config.pricelist_id.id,
            "name": "Order %s" % uuid,
            "last_order_preparation_change": "{}",
            "lines": [line],
            "partner_id": False,
            "session_id": self.pos_session.id,
            "payment_ids": [payment],
            "uuid": uuid,
            "user_id": self.env.uid,
            "to_invoice": True,
            "timbro_document_code": "32",
        }

    def test_anonymous_partner_is_company_scoped_and_tax_id_free(self):
        self.assertEqual(self.config.timbro_anonymous_partner_id, self.anonymous)
        with self.assertRaises(ValidationError):
            self.anonymous.vat = "101010101"

    def test_paid_pos_sync_twice_creates_one_invoice_payment_stock_and_outbox(self):
        session = self._open_session()
        self.pos_session = session
        self.currency = session.currency_id
        self.pricelist = self.config.pricelist_id
        order_data = self._ui_order_data("timbro-e2e-0001")
        first = self.env["pos.order"].sync_from_ui([deepcopy(order_data)])
        order = self.env["pos.order"].browse(first["pos.order"][0]["id"])
        self.assertEqual(order.state, "done")
        self.assertTrue(order.account_move)
        self.assertEqual(order.account_move.state, "posted")
        self.assertEqual(order.account_move.l10n_latam_document_type_id.code, "32")
        self.assertEqual(order.timbro_fiscal_state, "fiscal_pending")

        invoice_id = order.account_move.id
        payment_count = self.env["pos.payment"].search_count([("pos_order_id", "=", order.id)])
        picking_count = self.env["stock.picking"].search_count([("pos_order_id", "=", order.id)])
        move_count = self.env["stock.move"].search_count([("picking_id.pos_order_id", "=", order.id)])
        outbox_domain = [("move_id", "=", invoice_id)]
        outbox = self.env["l10n_do_timbro.outbox"].sudo()
        self.assertEqual(outbox.search_count(outbox_domain), 1)

        second = self.env["pos.order"].sync_from_ui([deepcopy(order_data)])
        order.invalidate_recordset()
        self.assertEqual(second["pos.order"][0]["id"], order.id)
        self.assertEqual(order.account_move.id, invoice_id)
        self.assertEqual(self.env["account.move"].search_count([("id", "=", invoice_id)]), 1)
        self.assertEqual(self.env["pos.payment"].search_count([("pos_order_id", "=", order.id)]), payment_count)
        self.assertEqual(self.env["stock.picking"].search_count([("pos_order_id", "=", order.id)]), picking_count)
        self.assertEqual(self.env["stock.move"].search_count([("picking_id.pos_order_id", "=", order.id)]), move_count)
        self.assertEqual(outbox.search_count(outbox_domain), 1)

        with self.assertRaises(UserError):
            order.write({"timbro_document_code": "31"})

    def test_client_config_cannot_override_session_authority(self):
        session = self._open_session()
        with self.assertRaises(ValidationError):
            self.env["pos.order"]._timbro_prepare_order({
                "session_id": session.id,
                "config_id": session.config_id.id + 999,
            })

    def test_non_timbro_invoice_context_keeps_core_pdf_default(self):
        order = self.env["pos.order"].new({"config_id": self.pos_config_usd.id})
        self.assertNotEqual(order._get_invoice_post_context().get("generate_pdf"), False)

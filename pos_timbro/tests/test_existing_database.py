# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from unittest.mock import patch

import odoo.addons.l10n_do_fiscal as l10n_do_fiscal
import odoo.addons.l10n_do_pos as l10n_do_pos
from odoo import Command, fields
from odoo.addons.l10n_do_timbro.tests.common import connect_timbro, fake_timbro
from odoo.addons.point_of_sale.tests.common import CommonPosTest
from odoo.tests.common import tagged

CEDULA = "00113918205"


@tagged("post_install", "-at_install")
class ExistingDatabaseTests(CommonPosTest):
    """Install the add-ons on a database with posted sales, bills, and point of sale orders, then issue e-CFs."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.company
        do, dop = cls.env.ref("base.do"), cls.env.ref("base.DOP")
        dop.active = True
        company.write(
            {"country_id": do.id, "account_fiscal_country_id": do.id, "currency_id": dop.id, "vat": "131793916"}
        )
        company.sudo().write(
            {"phone": "809-555-0100", "email": "legacy@example.com", "website": "https://legacy.example"}
        )
        tax_group = cls.env["account.tax.group"].search(
            [("company_id", "=", company.id), ("country_id", "=", do.id)], limit=1
        ) or cls.env["account.tax.group"].create(
            {"name": "Legacy ITBIS", "company_id": company.id, "country_id": do.id}
        )
        repartition = [
            Command.create({"repartition_type": "base"}),
            Command.create({"repartition_type": "tax", "account_id": cls.company_data["default_account_tax_sale"].id}),
        ]
        # The merchant's own tax, created before this add-on knew about DGII classifications.
        cls.tax = cls.env["account.tax"].create(
            {
                "name": "ITBIS del colmado",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": company.id,
                "tax_group_id": tax_group.id,
                "invoice_repartition_line_ids": repartition,
                "refund_repartition_line_ids": repartition,
            }
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Producto del colmado",
                "is_storable": True,
                "available_in_pos": True,
                "list_price": 100,
                "company_id": company.id,
                "taxes_id": [Command.set(cls.tax.ids)],
            }
        )
        cls.pricelist = cls.env["product.pricelist"].create({"name": "Legacy DOP", "currency_id": dop.id})
        cls.customer = cls.env["res.partner"].create({"name": "Juana Pérez", "vat": CEDULA})
        # A database that predates this add-on holds every contact with a tax ID as a company.
        cls.customer.is_company = True
        cls.anonymous = cls.env["res.partner"].create({"name": "Consumidor sin RNC", "company_id": company.id})

        # Posted sales and bills in journals without documents.
        cls.sales_journal = cls.company_data["default_journal_sale"]
        cls.purchase_journal = cls.company_data["default_journal_purchase"]
        for journal in (cls.sales_journal, cls.purchase_journal):
            journal.l10n_latam_use_documents = False
        cls.legacy_sale = cls._post_move("out_invoice", cls.sales_journal)
        cls.legacy_bill = cls._post_move("in_invoice", cls.purchase_journal)

        # A register that already sold, with its session closed.
        cash_journal = cls.company_data["default_journal_cash"].copy(default={"name": "Legacy cash", "code": "LCSH"})
        cls.cash_method = cls.cash_payment_method.copy(default={"name": "Legacy cash", "journal_id": cash_journal.id})
        cls.config = cls.env["pos.config"].create(
            {
                "name": "Caja del colmado",
                "company_id": company.id,
                "payment_method_ids": [Command.set(cls.cash_method.ids)],
                "use_pricelist": True,
                "available_pricelist_ids": [Command.set(cls.pricelist.ids)],
                "pricelist_id": cls.pricelist.id,
                # The register predates the add-ons, so it has no fiscal family.
                "l10n_do_pos_fiscal_family": False,
            }
        )
        cls.legacy_pos_journal = cls.config.journal_id
        cls.legacy_pos_journal.l10n_latam_use_documents = False
        session = cls._open_session(cls.config)
        cls.legacy_order = cls._sync(session, "legacy-pos-order", to_invoice=True, partner_id=cls.customer.id)
        assert session.close_session_from_ui()["status"]
        cls.legacy_pos_invoice = cls.legacy_order.account_move

    @classmethod
    def _post_move(cls, move_type, journal):
        move = cls.env["account.move"].create(
            {
                "move_type": move_type,
                "journal_id": journal.id,
                "partner_id": cls.customer.id,
                "invoice_date": fields.Date.today(),
                "invoice_line_ids": [
                    Command.create({"name": "Antes", "quantity": 1, "price_unit": 100, "tax_ids": cls.tax.ids})
                ],
            }
        )
        move.action_post()
        return move

    @classmethod
    def _open_session(cls, config):
        config.open_ui()
        session = config.current_session_id
        session.set_opening_control(0, None)
        return session

    @classmethod
    def _sync(cls, session, uuid, to_invoice=False, **values):
        price = 100.0
        tax = cls.tax.compute_all(price, cls.env.ref("base.DOP"), 1, product=cls.product)
        now = fields.Datetime.to_string(fields.Datetime.now())
        order_data = {
            "uuid": uuid,
            "name": f"Order {uuid}",
            "session_id": session.id,
            "pricelist_id": session.config_id.pricelist_id.id,
            "user_id": cls.env.uid,
            "partner_id": False,
            "date_order": now,
            "to_invoice": to_invoice,
            "amount_paid": tax["total_included"],
            "amount_return": 0,
            "amount_tax": tax["total_included"] - tax["total_excluded"],
            "amount_total": tax["total_included"],
            "lines": [
                (
                    0,
                    0,
                    {
                        "id": 1,
                        "product_id": cls.product.id,
                        "qty": 1,
                        "price_unit": price,
                        "price_subtotal": tax["total_excluded"],
                        "price_subtotal_incl": tax["total_included"],
                        "tax_ids": [(6, 0, cls.tax.ids)],
                    },
                )
            ],
            "payment_ids": [
                (0, 0, {"amount": tax["total_included"], "name": now, "payment_method_id": cls.cash_method.id})
            ],
            **values,
        }
        cls.env["pos.order"].sync_from_ui([order_data])
        return cls.env["pos.order"].search([("uuid", "=", uuid)])

    def _install_the_add_ons(self):
        """Run what Odoo runs after it installs the modules on this database."""
        l10n_do_fiscal.post_init_hook(self.env)
        l10n_do_pos.post_init_hook(self.env)
        self.env.invalidate_all()

    def test_a_database_with_data_invoices_correctly_after_the_install(self):
        timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        self.assertFalse(self.legacy_sale.l10n_latam_use_documents)

        self._install_the_add_ons()

        # The new fiscal sales journal is the default; the posted history is untouched.
        fiscal = self.company._l10n_do_fiscal_default_sales_journal()
        self.assertEqual((fiscal.code, fiscal.l10n_latam_use_documents), ("FISC", True))
        self.assertNotIn(fiscal, self.sales_journal | self.legacy_pos_journal)
        for move in (self.legacy_sale, self.legacy_bill, self.legacy_pos_invoice):
            self.assertEqual(move.state, "posted")
            self.assertFalse(move.l10n_latam_use_documents)
        self.assertEqual(self.config.journal_id, fiscal)

        # A cédula holder is a person now, and the merchant's own tax waits for its classification.
        self.assertFalse(self.customer.is_company)
        self.assertIn(self.tax, self.company._l10n_do_fiscal_unclassified_taxes())
        self.assertEqual(self.tax.l10n_do_tax_classification_suggestion, "itbis_18")
        self.tax.action_l10n_do_fiscal_accept_suggestion()
        self.assertEqual(self.tax.l10n_do_tax_classification, "itbis_18")

        # The next sale from Invoicing opens in the fiscal journal and receives its e-NCF.
        connect_timbro(self.company)
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.company.l10n_do_final_consumer_partner_id.id,
                "invoice_line_ids": [
                    Command.create({"name": "Después", "quantity": 1, "price_unit": 100, "tax_ids": self.tax.ids})
                ],
            }
        )
        self.assertEqual(invoice.journal_id, fiscal)
        self.assertEqual(invoice.l10n_latam_document_type_id.code, "32")
        invoice.action_post()
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()
        self.assertEqual([request["type"] for request in timbro.created], ["E32"])
        self.assertEqual(invoice.timbro_fiscal_number, "E320000000001")

        # The register issues e-CFs too once the merchant picks the E series.
        self.config.l10n_do_pos_fiscal_family = "e"
        session = self._open_session(self.config)
        order = self._sync(session, "after-install-order")
        self.assertEqual(order.account_move.journal_id, fiscal)
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()
        self.assertEqual([request["type"] for request in timbro.created], ["E32", "E32"])
        self.assertEqual(order.timbro_fiscal_state, "fiscal_issued")
        # The history is still outside Timbro.
        self.assertEqual(self.legacy_sale.timbro_invoice_status, "not_queued")
        self.assertEqual(self.legacy_pos_invoice.timbro_invoice_status, "not_queued")

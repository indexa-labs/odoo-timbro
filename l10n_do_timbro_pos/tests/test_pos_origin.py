# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import hashlib
from unittest.mock import patch

import httpx
from lxml import html
from odoo import Command, fields
from odoo.addons.l10n_do_fiscal.tests.common import fake_taxpayer_directory
from odoo.addons.l10n_do_timbro.tests.common import PDF, connect_timbro, fake_timbro
from odoo.addons.point_of_sale.models.pos_order import PosOrder as CorePosOrder
from odoo.addons.point_of_sale.tests.common import CommonPosTest
from odoo.exceptions import UserError
from odoo.tests.common import tagged

from .common import fiscal_header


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
                "l10n_do_tax_classification": "itbis_18",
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
        cls.company.l10n_do_final_consumer_partner_id = cls.anonymous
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
        cls.company.sudo().write(
            {
                "vat": "131793916",
                "phone": "809-555-0100",
                "email": "pos-source@example.com",
                "website": "https://pos-source.example",
            }
        )
        connect_timbro(cls.company)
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

    def _ui_order_data(
        self, uuid, *, to_invoice=False, payment=None, qty=1, refunded_line=None, full_product_name=None
    ):
        price_unit = self.pricelist._get_product_price(self.product, 1)
        tax_values = self.tax.compute_all(
            price_unit,
            self.currency,
            qty,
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
                "qty": qty,
                "tax_ids": [(6, 0, self.tax.ids)],
                **({"refunded_orderline_id": refunded_line.id} if refunded_line else {}),
                **({"full_product_name": full_product_name} if full_product_name else {}),
            },
        )
        payment = (
            0,
            0,
            {
                "amount": tax_values["total_included"],
                "name": fields.Datetime.to_string(fields.Datetime.now()),
                "payment_method_id": self.cash_method.id,
                **(payment or {}),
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
            "l10n_do_document_code": False if refunded_line else "32",
        }

    def _sync(self, uuid, **options):
        self.env["pos.order"].sync_from_ui([self._ui_order_data(uuid, **options)])
        return self.env["pos.order"].search([("uuid", "=", uuid)])

    def _paid_e32_with_a_failed_deferred_attempt(self, timbro, uuid, *, email="consumidor@example.com"):
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        self.anonymous.email = email
        self.pos_session = self._open_session()
        order = self._sync(uuid, to_invoice=True)
        invoice = order.account_move
        self.assertTrue(order.defer_invoice_pdf)
        self.assertFalse(invoice.invoice_pdf_report_id)
        # The native job runs once before Timbro has accepted the e-CF, refuses, and clears its flag.
        self.env["pos.order"]._process_deferred_invoice_orders()
        self.assertFalse(order.defer_invoice_pdf)
        self.assertFalse(invoice.is_move_sent)
        self.assertFalse(timbro.deliveries)
        return order, invoice

    def test_a_new_register_starts_with_the_e_series_once_timbro_is_connected(self):
        self.assertEqual(
            self.env["pos.config"].default_get(["l10n_do_pos_fiscal_family"]), {"l10n_do_pos_fiscal_family": "e"}
        )
        unconnected = self.env["res.company"].create(
            {"name": "Colmado sin Timbro", "country_id": self.company.country_id.id}
        )
        self.assertEqual(self.env["pos.config"]._l10n_do_pos_default_fiscal_family(unconnected), "b")

    def test_connecting_gives_the_e_series_to_registers_that_never_sold_on_b(self):
        def b_register(name, **values):
            return self.env["pos.config"].create(
                {
                    "name": name,
                    "company_id": self.company.id,
                    "l10n_do_pos_fiscal_family": "b",
                    "payment_method_ids": [Command.set([])],
                    **values,
                }
            )

        unused = b_register("Set up before Conectar")
        open_session = b_register("Open on B")
        self.env["pos.session"].create({"config_id": open_session.id})
        sold_on_b = b_register("Sold on B")
        session = self.env["pos.session"].create({"config_id": sold_on_b.id})
        self.env["pos.order"].create(
            {"session_id": session.id, "amount_tax": 0, "amount_total": 0, "amount_paid": 0, "amount_return": 0}
        )
        session.state = "closed"
        refused = b_register("Closes into a miscellaneous journal")
        refused.closing_journal_id = self.company_data["default_journal_misc"]

        for _connection in range(2):
            self.company._timbro_connected()
            self.assertEqual(unused.l10n_do_pos_fiscal_family, "e")
            self.assertEqual(open_session.l10n_do_pos_fiscal_family, "b")
            self.assertEqual(sold_on_b.l10n_do_pos_fiscal_family, "b")
            self.assertEqual(refused.l10n_do_pos_fiscal_family, "b")

    def test_the_opening_warning_names_the_document_types_timbro_cannot_issue_yet(self):
        integration = self.company._timbro_integration()
        self.assertFalse(self.config._timbro_readiness_warning())
        integration.invoices_unready_document_codes = "31,34,47"
        warning = self.config._timbro_readiness_warning()
        document_type = self.env["l10n_latam.document.type"]._timbro_for_code
        self.assertIn(f"{document_type('31').name}, {document_type('34').name}.", warning)
        self.assertNotIn(document_type("32").name, warning)
        self.assertNotIn(document_type("47").name, warning)

    def test_a_deferred_attempt_before_acceptance_delivers_through_timbro_once_the_files_are_archived(self):
        timbro = self.enterContext(fake_timbro())
        order, invoice = self._paid_e32_with_a_failed_deferred_attempt(timbro, "pos-defer-timbro-0001")

        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

        [delivery] = timbro.deliveries.values()
        self.assertEqual(delivery["recipientEmail"], "consumidor@example.com")
        self.assertTrue(invoice.is_move_sent)
        self.assertEqual(invoice.invoice_pdf_report_id.raw.content, PDF)
        self.env["pos.order"]._process_deferred_invoice_orders()
        self.assertEqual(len(timbro.deliveries), 1)

    def test_a_deferred_attempt_before_acceptance_emails_from_odoo_when_odoo_is_the_sender(self):
        timbro = self.enterContext(fake_timbro())
        self.company.timbro_ecf_sender = "odoo"
        order, invoice = self._paid_e32_with_a_failed_deferred_attempt(timbro, "pos-defer-odoo-0001")

        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

        self.assertFalse(timbro.deliveries)
        self.assertTrue(invoice.is_move_sent)
        mail = self.env["mail.mail"].search([("model", "=", "account.move"), ("res_id", "=", invoice.id)])
        self.assertEqual(len(mail), 1)
        self.assertEqual(
            sorted(attachment.raw.content for attachment in mail.attachment_ids),
            sorted([PDF, timbro.signed_files[invoice.timbro_invoice_id]]),
        )

    def test_a_deferred_attempt_before_acceptance_leaves_a_note_when_the_customer_has_no_email(self):
        timbro = self.enterContext(fake_timbro())
        order, invoice = self._paid_e32_with_a_failed_deferred_attempt(timbro, "pos-defer-note-0001", email=False)

        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env["l10n_do_timbro.outbox"]._cron_drain()

        self.assertFalse(timbro.deliveries)
        self.assertFalse(invoice.is_move_sent)
        self.assertFalse(invoice.invoice_pdf_report_id)
        self.assertIn("no email address", "".join(invoice.message_ids.mapped("body")))

    def test_the_native_deferred_attempt_still_delivers_when_it_runs_after_acceptance(self):
        timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        self.anonymous.email = "consumidor@example.com"
        self.pos_session = self._open_session()
        order = self._sync("pos-defer-late-0001", to_invoice=True)
        self.assertTrue(order.defer_invoice_pdf)

        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.assertEqual(len(timbro.deliveries), 0)
        self.env["pos.order"]._process_deferred_invoice_orders()

        self.assertEqual(len(timbro.deliveries), 1)

    def _receipt_email_attachments(self, order, *, after_core=False):
        self.env.invalidate_all()
        if after_core:
            # Stands in for an add-on such as pos_loyalty, whose gift card PDF is appended after core's list.
            core_method = CorePosOrder._get_mail_attachments

            def with_gift_card(record, name, ticket, basic_ticket):
                attachments = core_method(record, name, ticket, basic_ticket)
                gift_card = record.env["ir.attachment"].create(
                    {"name": name + ".pdf", "raw": b"gift-card", "res_model": "pos.order", "res_id": record.id}
                )
                return [*attachments, (4, gift_card.id)]

            with patch.object(CorePosOrder, "_get_mail_attachments", with_gift_card):
                attachments = order._get_mail_attachments(order.name, b"receipt", None)
        else:
            attachments = order._get_mail_attachments(order.name, b"receipt", None)
        return self.env["ir.attachment"].browse(attachment_id for _command, attachment_id in attachments)

    def test_the_receipt_email_of_an_e_series_sale_leaves_the_pdf_to_timbro_when_timbro_sends_the_e_cf(self):
        timbro = self.enterContext(fake_timbro())
        order, invoice = self._paid_e32_with_a_failed_deferred_attempt(timbro, "pos-receipt-mail-0001")
        self.assertEqual(self.env.company.timbro_ecf_sender, "timbro")

        self.assertEqual(self._receipt_email_attachments(order).mapped("mimetype"), ["image/jpeg"])

        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env["l10n_do_timbro.outbox"]._cron_drain()

        self.assertEqual(len(timbro.deliveries), 1)
        self.assertEqual(self._receipt_email_attachments(order).mapped("mimetype"), ["image/jpeg"])
        self.assertEqual(self.env["ir.attachment"].search_count([("name", "=", order.name + ".pdf")]), 0)

        self.env.cr.execute("UPDATE pos_order SET l10n_do_pos_fiscal_family = 'b' WHERE id = %s", [order.id])
        names = self._receipt_email_attachments(order).mapped("name")
        self.assertEqual(names, ["Receipt-" + order.name + ".jpg", order.name + ".pdf"])

    def test_the_receipt_email_of_an_e_series_sale_carries_the_archived_pdf_only_after_acceptance_when_odoo_sends(self):
        timbro = self.enterContext(fake_timbro())
        self.company.timbro_ecf_sender = "odoo"
        order, invoice = self._paid_e32_with_a_failed_deferred_attempt(timbro, "pos-receipt-mail-0002")

        self.assertEqual(self._receipt_email_attachments(order).mapped("mimetype"), ["image/jpeg"])

        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env["l10n_do_timbro.outbox"]._cron_drain()

        after = self._receipt_email_attachments(order)
        self.assertEqual(after.mapped("mimetype"), ["image/jpeg", "application/pdf"])
        self.assertEqual(after[-1].raw.content, PDF)
        self.assertEqual(self.env["ir.attachment"].search_count([("name", "=", order.name + ".pdf")]), 0)

    def test_the_receipt_email_of_an_e_series_sale_carries_the_pdf_when_timbro_has_no_buyer_email_to_send_to(self):
        timbro = self.enterContext(fake_timbro())
        order, invoice = self._paid_e32_with_a_failed_deferred_attempt(timbro, "pos-receipt-mail-0004", email=False)
        self.assertEqual(self.env.company.timbro_ecf_sender, "timbro")
        self.assertFalse(invoice.partner_id.email)

        self.assertEqual(self._receipt_email_attachments(order).mapped("mimetype"), ["image/jpeg"])

        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env["l10n_do_timbro.outbox"]._cron_drain()

        self.assertFalse(timbro.deliveries)
        after = self._receipt_email_attachments(order)
        self.assertEqual(after.mapped("mimetype"), ["image/jpeg", "application/pdf"])
        self.assertEqual(after[-1].raw.content, PDF)

    def test_the_receipt_email_of_an_e_series_sale_carries_the_pdf_when_timbro_could_not_take_the_email(self):
        timbro = self.enterContext(fake_timbro())
        order, invoice = self._paid_e32_with_a_failed_deferred_attempt(timbro, "pos-receipt-mail-0005")
        refused = UserError("Timbro is unavailable.")
        with patch.object(self.env.registry["account.move"], "_timbro_deliver", autospec=True, side_effect=refused):
            self.env["l10n_do_timbro.outbox"]._cron_drain()
            self.env["l10n_do_timbro.outbox"]._cron_drain()

        self.assertFalse(timbro.deliveries)
        self.assertFalse(invoice.timbro_delivery_state)
        after = self._receipt_email_attachments(order)
        self.assertEqual(after.mapped("mimetype"), ["image/jpeg", "application/pdf"])
        self.assertEqual(after[-1].raw.content, PDF)

    def test_the_receipt_email_of_an_e_series_sale_carries_the_pdf_when_timbro_reports_the_email_failed(self):
        timbro = self.enterContext(fake_timbro())
        timbro.delivery_state = "failed"
        order, invoice = self._paid_e32_with_a_failed_deferred_attempt(timbro, "pos-receipt-mail-0006")

        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env["l10n_do_timbro.outbox"]._cron_drain()

        self.assertEqual(len(timbro.deliveries), 1)
        self.assertEqual(invoice.timbro_delivery_state, "failed")
        after = self._receipt_email_attachments(order)
        self.assertEqual(after.mapped("mimetype"), ["image/jpeg", "application/pdf"])
        self.assertEqual(after[-1].raw.content, PDF)

    def test_the_receipt_email_of_an_e_series_sale_keeps_an_attachment_added_after_the_invoice_pdf(self):
        timbro = self.enterContext(fake_timbro())
        self.company.timbro_ecf_sender = "odoo"
        order, invoice = self._paid_e32_with_a_failed_deferred_attempt(timbro, "pos-receipt-mail-0003")

        before = self._receipt_email_attachments(order, after_core=True)
        self.assertEqual([attachment.raw.content for attachment in before], [b"receipt", b"gift-card"])

        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env["l10n_do_timbro.outbox"]._cron_drain()

        after = self._receipt_email_attachments(order, after_core=True)
        self.assertEqual([attachment.raw.content for attachment in after], [b"receipt", b"gift-card", PDF])

    def test_a_sale_in_hours_is_invoiced_as_dgii_unit_19(self):
        timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        self.product.uom_id = self.env.ref("uom.product_uom_hour")
        self.pos_session = self._open_session()
        order = self._sync("pos-origin-hours-0001", qty=2)
        self.assertEqual(order.lines.product_uom_id, self.env.ref("uom.product_uom_hour"))
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        [request] = timbro.created
        [item] = request["items"]
        self.assertEqual((item["unit"], item["quantity"]), ("hour", "2.00"))

    def test_the_e_cf_names_each_item_as_its_ticket_does(self):
        timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        self.product.description_sale = "Salsa pomodoro, mozzarella y pepperoni."
        self.pos_session = self._open_session()
        order = self._sync("pos-origin-ticket-name-0001", full_product_name="Pepperoni (8 pedazos, Relleno de queso)")
        self.assertEqual(order.account_move.invoice_line_ids.name, "Salsa pomodoro, mozzarella y pepperoni.")
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        [request] = timbro.created
        [item] = request["items"]
        self.assertEqual(item["description"], "Pepperoni (8 pedazos, Relleno de queso)")
        self.assertEqual(item["additionalDescription"], "Salsa pomodoro, mozzarella y pepperoni.")

    def test_a_negative_sale_that_is_not_a_return_is_refused(self):
        self.pos_session = self._open_session()
        with self.assertRaisesRegex(UserError, "Use Refund from the orders list"):
            self._sync("pos-negative-sale", qty=-1)

    def test_the_tickets_of_a_credit_invoice_and_its_return_carry_what_the_dgii_requires(self):
        self.enterContext(fake_timbro())
        self.enterContext(fake_taxpayer_directory({}))
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        buyer = self.env["res.partner"].create(
            {"name": "Cliente Crédito Fiscal", "vat": "101850043", "country_id": self.company.country_id.id}
        )
        exempt = self.tax.copy({"name": "POS source exempt", "amount": 0, "l10n_do_tax_classification": "exempt"})
        self.pos_session = self._open_session()
        sale_data = self._ui_order_data("pos-origin-e31-0001", to_invoice=True)
        [(_create, _id, taxed)] = sale_data["lines"]
        exempt_line = {**taxed, "id": 2, "price_subtotal": 50, "price_subtotal_incl": 50, "price_unit": 50}
        sale_data["lines"].append((0, 0, {**exempt_line, "tax_ids": [(6, 0, exempt.ids)]}))
        sale_data["payment_ids"][0][2]["amount"] = 168
        sale_data.update(
            {"partner_id": buyer.id, "l10n_do_document_code": "31", "amount_paid": 168, "amount_total": 168}
        )
        self.env["pos.order"].sync_from_ui([sale_data])
        sale = self.env["pos.order"].search([("uuid", "=", "pos-origin-e31-0001")])
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

        # Informe Técnico e-CF, 18.2.1: the sequence expiry, then the issue date and the buyer as the e-CF names them.
        receipt = sale.with_context(lang="en_US").order_receipt_generate_html()
        self.assertEqual(
            fiscal_header(receipt)[4:],
            [
                "Factura de Crédito Fiscal Electrónica",
                "e-NCF: E310000000001",
                "Fecha Vencimiento: 31-12-2027",
                "Fecha de Emisión: 01-10-2026",
                "Razón Social Cliente: Cliente Crédito Fiscal",
                "RNC Cliente: 101850043",
            ],
        )
        # The buyer prints once, in the fiscal header.
        self.assertEqual(receipt.count("Cliente Crédito Fiscal"), 1)
        # Informe Técnico e-CF, 18.2.2: only the exempt line starts with "E".
        names = html.fromstring(receipt).xpath("//div[@name='product-name']/text()")
        self.assertEqual(sorted(names), ["E POS source product", "POS source product"])

        return_data = self._ui_order_data("pos-origin-e34-0001", to_invoice=True, qty=-1, refunded_line=sale.lines[0])
        return_data["partner_id"] = buyer.id
        self.env["pos.order"].sync_from_ui([return_data])
        refund = self.env["pos.order"].search([("uuid", "=", "pos-origin-e34-0001")])
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

        # A Nota de Crédito has no sequence expiry and names the modified e-NCF and the modification in words.
        self.assertEqual(
            fiscal_header(refund.order_receipt_generate_html())[4:],
            [
                "Nota de Crédito Electrónica",
                "e-NCF: E340000000002",
                "e-NCF Modificado: E310000000001",
                "Corrige montos del NCF modificado",
                "Fecha de Emisión: 01-10-2026",
                "Razón Social Cliente: Cliente Crédito Fiscal",
                "RNC Cliente: 101850043",
            ],
        )

    def test_a_reprinted_ticket_marks_the_lines_the_signed_e_cf_declares_exempt(self):
        self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        exempt = self.tax.copy({"name": "POS source exempt", "amount": 0, "l10n_do_tax_classification": "exempt"})
        bread = self.product.copy({"name": "POS source bread", "taxes_id": [(6, 0, exempt.ids)]})
        self.pos_session = self._open_session()
        sale_data = self._ui_order_data("pos-origin-exempt-reprint-0001", to_invoice=True)
        [(_create, _id, taxed)] = sale_data["lines"]
        exempt_line = {**taxed, "id": 2, "price_subtotal": 50, "price_subtotal_incl": 50, "price_unit": 50}
        sale_data["lines"].append((0, 0, {**exempt_line, "product_id": bread.id, "tax_ids": [(6, 0, exempt.ids)]}))
        sale_data["payment_ids"][0][2]["amount"] = 168
        sale_data.update({"amount_paid": 168, "amount_total": 168})
        self.env["pos.order"].sync_from_ui([sale_data])
        sale = self.env["pos.order"].search([("uuid", "=", "pos-origin-exempt-reprint-0001")])
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        exempt_sale_line = sale.lines.filtered(lambda line: line.tax_ids == exempt)

        # Reclassifying the taxes after the DGII accepted the e-CF leaves the ticket as the e-CF was signed.
        exempt.l10n_do_tax_classification = "itbis_18"
        self.tax.l10n_do_tax_classification = "exempt"
        self.env.invalidate_all()

        self.assertEqual(sale.timbro_fiscal_state, "fiscal_issued")
        self.assertEqual(sale.timbro_receipt_identity["exempt_lines"], [exempt_sale_line.uuid])
        # Informe Técnico e-CF, 18.2.2: only the line the e-CF declares exempt starts with "E".
        receipt = sale.with_context(lang="en_US").order_receipt_generate_html()
        names = html.fromstring(receipt).xpath("//div[@name='product-name']/text()")
        self.assertEqual(sorted(names), ["E POS source bread", "POS source product"])

    def test_a_sale_is_issued_only_once_its_signed_xml_is_archived(self):
        timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        serve, served = timbro._file, []

        def serve_another_xml_first(invoice, kind):
            response = serve(invoice, kind)
            if kind != "xml" or served:
                return response
            served.append(invoice["id"])
            # The first signed XML Odoo downloads is not the one Timbro projects.
            other = b"<ECF/>"
            headers = {name: value for name, value in response.headers.items() if name != "content-length"}
            headers["timbro-file-sha256"] = hashlib.sha256(other).hexdigest()
            return httpx.Response(200, content=other, headers=headers)

        self.enterContext(patch.object(timbro, "_file", serve_another_xml_first))
        self.pos_session = self._open_session()
        sale = self._sync("pos-late-xml-0001", to_invoice=True)
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

        # The DGII accepted the e-CF, but the register keeps waiting for the signed XML the ticket prints from.
        self.assertEqual(served, [sale.account_move.timbro_invoice_id])
        self.assertEqual(sale.account_move.timbro_invoice_status, "accepted")
        self.assertEqual(sale.timbro_fiscal_state, "fiscal_pending")
        self.assertFalse(sale.timbro_receipt_identity)

        row = self.env["l10n_do_timbro.outbox"].sudo().search([("move_id", "=", sale.account_move.id)])
        row.with_context(timbro_internal_outbox=True).next_attempt_at = fields.Datetime.now()
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

        self.assertEqual(sale.timbro_fiscal_state, "fiscal_issued")
        self.assertEqual(sale.timbro_receipt_identity["number"], "E320000000001")

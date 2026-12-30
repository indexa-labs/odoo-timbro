import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

from odoo import Command, fields
from odoo.addons.l10n_do_fiscal.models.account_move import AccountMove as FiscalAccountMove
from odoo.addons.l10n_do_timbro.mapping import SUPPORTED_DOCUMENT_TYPES
from odoo.addons.l10n_do_timbro.models.account_move import AccountMove as TimbroAccountMove
from odoo.exceptions import AccessError, RedirectWarning, UserError, ValidationError
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged
from psycopg2.errors import SerializationFailure

from .common import PDF, business, connect_signed_in, dominican_company, fake_timbro, problem


@tagged("post_install", "-at_install")
class TimbroDominicanInvoicingTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env, cls.company, cls.journal, cls.tax = dominican_company(cls.env)
        cls.invoice_user = new_test_user(
            cls.env,
            login="timbro-do-invoice-user",
            groups="account.group_account_invoice",
            company_id=cls.company.id,
            company_ids=[Command.set(cls.company.ids)],
        )

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        connect_signed_in(self.company)

    def _sale(self, lines, partner=None):
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": (partner or self.company.l10n_do_final_consumer_partner_id).id,
                "invoice_line_ids": [
                    Command.create({"name": name, "quantity": 1, "price_unit": price, "tax_ids": self.tax.ids})
                    for name, price in lines
                ],
            }
        )

    def _posted_sale(self, partner=None):
        move = self._sale([("Café", 100)], partner)
        move.action_post()
        return move

    def _row(self, move):
        return self.env["l10n_do_timbro.outbox"].search([("move_id", "=", move.id)])

    def _drain(self):
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()

    def _fiscal_files(self, move):
        attachments = (
            self.env["ir.attachment"]
            .sudo()
            .search([("res_model", "=", "account.move"), ("res_id", "=", move.id), ("timbro_file_kind", "!=", False)])
        )
        return {attachment.timbro_file_kind: attachment.raw.content for attachment in attachments}

    def test_consumer_invoice_is_issued_once_as_e32_with_its_files(self):
        first = self._posted_sale()
        second = self._posted_sale()
        self.assertEqual(first.l10n_latam_document_type_id.code, "32")
        self.assertEqual(first.name, f"* {first.id}")

        self._drain()
        self._drain()

        self.assertEqual([request["type"] for request in self.timbro.created], ["E32", "E32"])
        self.assertEqual(first.name, "E320000000001")
        self.assertEqual(second.name, "E320000000002")
        self.assertEqual(first._l10n_do_get_ncf(), first.name)
        self.assertEqual(first.timbro_invoice_status, "accepted")
        self.assertEqual(
            self._fiscal_files(first), {"xml": self.timbro.signed_files[first.timbro_invoice_id], "pdf": PDF}
        )
        names = first.env["ir.attachment"].sudo().search([("res_id", "=", first.id), ("timbro_file_kind", "!=", False)])
        self.assertEqual(sorted(names.mapped("name")), ["E320000000001.pdf", "E320000000001.xml"])
        html = self.env["ir.actions.report"]._render_qweb_html("account.account_invoices", first.ids)[0]
        self.assertIn(first.name, html.decode())

    def test_only_a_connected_company_proposes_e_cf(self):
        buyer = self.env["res.partner"].create({"name": "Cliente con RNC", "vat": "101850043"})
        consumer = self.company.l10n_do_final_consumer_partner_id

        def proposed():
            return [
                self._sale([("Café", 100)], partner).l10n_latam_document_type_id.doc_code_prefix
                for partner in (buyer, consumer)
            ]

        self.assertEqual(proposed(), ["E31", "E32"])
        self.company._timbro_switch_to_live()
        self.assertEqual(proposed(), ["E31", "E32"])
        self.company._timbro_mark_revoked()
        self.assertEqual(proposed(), ["B01", "B02"])

    def test_the_e_invoicing_step_opens_the_shared_setup(self):
        data = self.journal._get_onboarding_action_data()
        self.assertEqual(data["title"], "Set Up Your Company")
        self.assertEqual(data["action"]["res_model"], "l10n_do_fiscal.setup.checklist")
        checklist = self.env["l10n_do_fiscal.setup.checklist"].browse(data["action"]["res_id"])
        self.assertEqual(checklist.company_id, self.company)

    def test_setup_opens_account_settings_for_the_selected_company(self):
        self.assertTrue(self.company._l10n_do_fiscal_setup_checklist().l10n_do_fiscal_issues_ecf)

        action = self.company.action_l10n_do_timbro_open_settings()

        self.assertEqual(action["res_model"], "res.config.settings")
        self.assertEqual(action["context"]["module"], "account")
        self.assertEqual(action["context"]["default_company_id"], self.company.id)
        settings_defaults = (
            self.env["res.config.settings"]
            .with_company(self.env.ref("base.main_company"))
            .with_context(**action["context"])
            .default_get(["company_id"])
        )
        self.assertEqual(settings_defaults["company_id"], self.company.id)

    def test_unconnected_setup_prompts_connection_without_claiming_readiness(self):
        self.company._timbro_disconnect()
        self.company.invalidate_recordset()

        self.assertFalse(self.company._l10n_do_fiscal_setup_checklist().l10n_do_fiscal_issues_ecf)

    def test_an_e_cf_timbro_is_still_processing_is_confirmed_in_the_same_drain(self):
        self.timbro.invoice_overrides = {"status": "processing"}
        move = self._posted_sale()

        def timbro_settles(_seconds):
            for invoice in self.timbro.invoices.values():
                invoice["status"] = "accepted"
            self._row(move).with_context(timbro_internal_outbox=True).next_attempt_at = fields.Datetime.now()

        with patch("odoo.addons.l10n_do_timbro.models.outbox.time.sleep", timbro_settles):
            self._drain()
        self.assertEqual(self._row(move).state, "succeeded")
        self.assertEqual(move.timbro_invoice_status, "accepted")

    def test_a_concurrent_change_to_the_invoice_is_retried_at_once(self):
        move = self._posted_sale()
        Outbox = type(self.env["l10n_do_timbro.outbox"])
        process = Outbox._process_claimed
        attempts = []

        def conflict_once(row):
            attempts.append(row.id)
            if len(attempts) == 1:
                raise SerializationFailure("could not serialize access due to concurrent update")
            return process(row)

        with (
            patch.object(Outbox, "_process_claimed", conflict_once),
            patch.object(self.env.cr, "rollback", lambda: None),
        ):
            self._drain()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(self._row(move).state, "succeeded")

    def test_a_revoked_connection_holds_the_queue_without_counting_an_attempt(self):
        first, second = self._posted_sale(), self._posted_sale()
        clients = dict(self.timbro.clients)
        self.timbro.clients.clear()

        self._drain()

        # The company stops being drained as soon as Timbro refuses it, so the second sale is not even claimed.
        self.assertEqual(self.company._timbro_integration().state, "revoked")
        self.assertEqual(
            [(self._row(move).state, self._row(move).failure_count) for move in (first, second)],
            [("retry", 0), ("pending", 0)],
        )
        self.assertEqual(self._row(first).last_error_code, "connection_not_ready")

        self.timbro.clients.update(clients)
        connect_signed_in(self.company)
        self._drain()
        self._drain()
        self.assertEqual([self._row(move).state for move in (first, second)], ["succeeded", "succeeded"])

    def test_another_e_invoicing_module_holds_e_cf_until_it_is_uninstalled(self):
        queued = self._posted_sale()
        self.assertEqual(self.company._timbro_invoicing_state_value(), "ready")

        with patch.object(self.env.registry, "_init_modules", self.env.registry._init_modules | {"l10n_do_edi"}):
            self.assertEqual(self.company._timbro_invoicing_state_value(), "conflict")
            self.assertIn("l10n_do_edi", self.company._timbro_invoicing_copy("conflict")[1])
            self.assertFalse(self.company._timbro_connection_blocker())
            with self.assertRaises(RedirectWarning) as raised:
                self._sale([("Café", 100)]).action_post()
            self.assertIn("Another electronic invoicing module is installed", raised.exception.args[0])

            self._drain()
            self.assertEqual(self.timbro.created, [])
            self.assertEqual(self._row(queued).state, "pending")

        self._drain()
        self.assertEqual([request["type"] for request in self.timbro.created], ["E32"])
        self.assertEqual(self._row(queued).state, "succeeded")

    def test_taxpayer_invoice_is_issued_as_e31_to_the_buyer(self):
        buyer = self.env["res.partner"].create(
            {
                "name": "Cliente con RNC",
                "vat": "101010101",
                "street": "Calle El Conde 1",
                "city": "Santo Domingo",
                "country_id": self.env.ref("base.do").id,
                "email": "cuentas-por-pagar-del-departamento-de-contabilidad@una-empresa-con-nombre-largo.com.do",
            }
        )
        move = self._posted_sale(buyer)
        self.assertEqual(move.l10n_latam_document_type_id.code, "31")

        self._drain()

        self.assertEqual(self.timbro.created[0]["buyer"]["taxId"], "101010101")
        self.assertEqual(self.timbro.created[0]["buyer"]["address"], "Calle El Conde 1, Santo Domingo")
        self.assertNotIn("email", self.timbro.created[0]["buyer"])
        self.assertEqual(move.name, "E310000000001")
        self.assertEqual(set(self._fiscal_files(move)), {"xml", "pdf"})

    def test_a_long_line_label_becomes_an_e_cf_item_name_that_fits(self):
        label = (
            "Emisión de comprobantes electrónicos para República Dominicana: de 01/09/2025 a 30/09/2025 (1 mes)\n"
            "Plan anual"
        )
        move = self._sale([(label, 100)])
        move.action_post()
        description = json.loads(self._row(move).payload_json)["items"][0]["description"]
        self.assertLessEqual(len(description), 80)
        self.assertTrue(description.startswith("Emisión de comprobantes electrónicos para República Dominicana"))
        self.assertTrue(description.endswith("…"))
        self.assertEqual(move.invoice_line_ids.name, label)

    def _posted_sale_of(self, product):
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": self.company.l10n_do_final_consumer_partner_id.id,
                "invoice_line_ids": [
                    Command.create(
                        {"product_id": product.id, "quantity": 1, "price_unit": 100, "tax_ids": self.tax.ids}
                    )
                ],
            }
        )
        move.action_post()
        return move

    def _pizza(self, name, **values):
        """A pizza sold in 6 and 8 slices, with a choice of crust that does not create variants."""
        attributes = self.env["product.attribute"].create(
            [
                {
                    "name": "Tamaño",
                    "value_ids": [Command.create({"name": "6 pedazos"}), Command.create({"name": "8 pedazos"})],
                },
                {
                    "name": "Borde",
                    "create_variant": "no_variant",
                    "value_ids": [
                        Command.create({"name": "Tradicional"}),
                        Command.create({"name": "Relleno de queso"}),
                    ],
                },
            ]
        )
        return self.env["product.template"].create(
            {
                "name": name,
                "list_price": 600,
                "taxes_id": [Command.set(self.tax.ids)],
                "attribute_line_ids": [
                    Command.create({"attribute_id": attribute.id, "value_ids": [Command.set(attribute.value_ids.ids)]})
                    for attribute in attributes
                ],
                **values,
            }
        )

    def _slices(self, pizza, size):
        return pizza.product_variant_ids.filtered(
            lambda variant: variant.product_template_attribute_value_ids.name == size
        )

    def test_an_item_is_named_by_its_product_and_described_by_its_sales_description(self):
        pizza = self._pizza(
            "4 Estaciones", description_sale="Salsa pomodoro, mozzarella, champiñones, ají y cebolla.\nHorno de leña."
        )
        six_slices = self._slices(pizza, "6 pedazos")
        six_slices.default_code = "PZ-4E-6"

        move = self._posted_sale_of(six_slices)

        [item] = json.loads(self._row(move).payload_json)["items"]
        self.assertEqual(item["description"], "4 Estaciones (6 pedazos)")
        self.assertEqual(item["additionalDescription"], pizza.description_sale)
        self.assertEqual(item["itemCodes"], [{"typeCode": "Interna", "code": "PZ-4E-6"}])
        # The invoice still prints the sales description under the product.
        self.assertEqual(move.invoice_line_ids.name, pizza.description_sale)

    def test_an_ordered_item_is_named_by_its_product_and_described_by_its_description_or_options(self):
        if "sale.order" not in self.env:
            self.skipTest("Sales is not installed")
        four_seasons = self._pizza(
            "4 Estaciones", description_sale="Salsa pomodoro, mozzarella, champiñones, ají y cebolla."
        )
        pepperoni = self._pizza("Pepperoni")
        stuffed_crust = pepperoni.attribute_line_ids.product_template_value_ids.filtered(
            lambda value: value.name == "Relleno de queso"
        )
        order = self.env["sale.order"].create(
            {
                "partner_id": self.company.l10n_do_final_consumer_partner_id.id,
                "order_line": [
                    Command.create({"product_id": self._slices(four_seasons, "6 pedazos").id}),
                    Command.create(
                        {
                            "product_id": self._slices(pepperoni, "8 pedazos").id,
                            "product_no_variant_attribute_value_ids": [Command.set(stuffed_crust.ids)],
                        }
                    ),
                ],
            }
        )
        order.action_confirm()
        invoice = order._create_invoices()
        invoice.action_post()

        items = json.loads(self._row(invoice).payload_json)["items"]
        self.assertEqual([item["description"] for item in items], ["4 Estaciones (6 pedazos)", "Pepperoni (8 pedazos)"])
        self.assertEqual(
            [item["additionalDescription"] for item in items],
            ["Salsa pomodoro, mozzarella, champiñones, ají y cebolla.", "Borde: Relleno de queso"],
        )
        # Odoo copies the order line's description, then its options, onto the invoice line.
        self.assertEqual(
            invoice.invoice_line_ids.mapped("name"),
            ["Salsa pomodoro, mozzarella, champiñones, ají y cebolla.", "Borde: Relleno de queso"],
        )

    def test_an_item_without_a_sales_description_is_named_without_its_internal_reference(self):
        coffee = self.env["product.product"].create({"name": "Café", "default_code": "CAF"})

        move = self._posted_sale_of(coffee)

        [item] = json.loads(self._row(move).payload_json)["items"]
        self.assertEqual(item["description"], "Café")
        self.assertNotIn("additionalDescription", item)
        self.assertEqual(item["itemCodes"], [{"typeCode": "Interna", "code": "CAF"}])

    def test_a_typed_line_declares_the_kind_it_was_given(self):
        move = self._sale([("Reparación de aire acondicionado", 2500), ("Filtro", 300)])
        move.invoice_line_ids[1].l10n_do_item_kind = "goods"
        move.action_post()

        items = json.loads(self._row(move).payload_json)["items"]
        self.assertEqual([item["kind"] for item in items], ["service", "good"])

    def test_a_refused_invoice_is_blocked_and_never_resent(self):
        self.timbro.refusal = problem(422, "validation_failed")
        move = self._posted_sale()
        self._drain()
        row = self._row(move)
        self.assertEqual(row.state, "blocked")
        self.assertEqual(row.last_error_code, "validation_failed")
        self.assertIn("Timbro rejected these fields (validation_failed): /x", row.last_error_message)
        self.assertEqual(move.timbro_invoice_status, "blocked")
        # Timbro would accept a resend now, so an empty log proves Odoo sent nothing more.
        self.timbro.refusal = None
        self._drain()
        self.assertEqual(self.timbro.created, [])

    def test_the_drain_saves_problems_in_the_business_language(self):
        self.env["res.lang"]._activate_lang("es_DO")
        self.company.partner_id.lang = "es_DO"
        # The cron runs as a user whose language is not the business's.
        drain = self.env["l10n_do_timbro.outbox"].with_context(lang="en_US")._cron_drain
        self.timbro.refusal = problem(422, "validation_failed")
        refused = self._posted_sale()
        drain()
        self.timbro.refusal = None
        self.timbro.invoice_overrides = {
            "status": "operatorRequired",
            "fiscalIdentity": {"type": "E32", "eNcf": "E320000000002", "signature": None},
        }
        held = self._posted_sale()
        drain()
        self.env.invalidate_all()

        self.assertEqual(
            self._row(refused).last_error_message,
            "Timbro rechazó estos campos (validation_failed): /x. Corrígelos e inténtalo de nuevo.",
        )
        self.assertEqual(refused.timbro_last_error_message, self._row(refused).last_error_message)
        self.assertEqual(
            held.timbro_last_error_message,
            "La DGII o Timbro necesitan que revises este comprobante en Timbro antes de continuar.",
        )

    def test_a_closed_invoice_is_issued_again_under_a_new_e_ncf(self):
        # Signing failed: Timbro assigned the e-NCF and never sent the e-CF to the DGII.
        self.timbro.invoice_overrides = {
            "status": "operatorRequired",
            "fiscalIdentity": {"type": "E32", "eNcf": "E320000000001", "signature": None},
        }
        move = self._posted_sale()
        self._drain()
        closed_id = move.timbro_invoice_id
        self.assertEqual((move.name, move.timbro_invoice_status), ("E320000000001", "intervention_required"))

        # An administrator closes it in Timbro. No event announces the closure, so the user checks the status.
        self.timbro.invoice_overrides = {}
        self.timbro.invoices[closed_id]["status"] = "closed"
        move.action_timbro_check_status()
        self._drain()

        source_id = move.timbro_source_id
        self.assertEqual(self.timbro.replaced, [closed_id])
        self.assertEqual(self.timbro.created[1]["invoiceReference"], f"{source_id}:v2")
        self.assertEqual(self.timbro.created[1]["source"], {"id": source_id, "version": "v2"})
        self.assertEqual((move.name, move.timbro_invoice_status), ("E320000000002", "accepted"))
        self.assertEqual(
            self._fiscal_files(move), {"xml": self.timbro.signed_files[move.timbro_invoice_id], "pdf": PDF}
        )
        self.assertTrue(any("E320000000001" in body for body in move.message_ids.mapped("body")))

        # A late event about the closed invoice leaves the reissued one as it is.
        self.company._timbro_handle_webhook_event({"type": "invoice.operator_required", "data": {"id": closed_id}})
        self._drain()
        self.assertEqual((move.timbro_fiscal_number, move.timbro_last_error_code), ("E320000000002", False))

    def test_a_closed_invoice_that_no_longer_maps_keeps_its_e_ncf_until_corrected(self):
        coffee = self.env["product.product"].create({"name": "Café", "type": "service", "default_code": "CAFE"})
        self.timbro.invoice_overrides = {
            "status": "operatorRequired",
            "fiscalIdentity": {"type": "E32", "eNcf": "E320000000001", "signature": None},
        }
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": self.journal.id,
                "partner_id": self.company.l10n_do_final_consumer_partner_id.id,
                "invoice_line_ids": [
                    Command.create({"product_id": coffee.id, "quantity": 1, "price_unit": 100, "tax_ids": self.tax.ids})
                ],
            }
        )
        move.action_post()
        self._drain()
        closed_id = move.timbro_invoice_id
        self.timbro.invoice_overrides = {}
        self.timbro.invoices[closed_id]["status"] = "closed"

        # The product reference stops being a valid e-CF item code before Odoo reads the closure.
        coffee.default_code = "C" * 36
        move.action_timbro_check_status()
        self._drain()
        self.assertEqual(self.timbro.replaced, [])
        self.assertEqual(
            (move.name, move.timbro_fiscal_number, move.timbro_source_version, move.timbro_invoice_status),
            ("E320000000001", "E320000000001", "v1", "closed"),
        )
        self.assertFalse(any("issuing this invoice again" in body for body in move.message_ids.mapped("body")))

        coffee.default_code = "CAFE"
        move.action_timbro_check_status()
        self._drain()
        self.assertEqual(self.timbro.replaced, [closed_id])
        self.assertEqual((move.name, move.timbro_source_version), ("E320000000002", "v2"))

    def test_an_e_cf_issued_before_timbro_keeps_its_number_and_is_never_sent(self):
        self.company._timbro_disconnect()
        move = self._sale([("Café", 100)])
        move.l10n_latam_document_type_id = self.env.ref("l10n_do.ecf_32")
        move._timbro_import_issued_document(
            "E320000000123", security_code="ABC123", verification_url="https://fc.dgii.gov.do/eCF/ConsultaTimbreFC"
        )
        move.action_post()
        self.assertEqual(move.name, "E320000000123")
        self.assertEqual(move.timbro_invoice_status, "imported")
        self.assertEqual(move.timbro_security_code, "ABC123")
        self.assertFalse(self._row(move))

        connect_signed_in(self.company)
        reversal = (
            self.env["account.move.reversal"]
            .with_context(active_model="account.move", active_ids=move.ids)
            .create({"journal_id": move.journal_id.id, "reason": "Devolución"})
        )
        note = self.env["account.move"].browse(reversal.refund_moves()["res_id"])
        note.action_post()
        wire = json.loads(self._row(note).payload_json)
        self.assertNotIn("originalInvoiceId", wire)
        self.assertEqual(
            wire["externalOriginal"],
            {"fiscalNumber": "E320000000123", "issuedOn": move.invoice_date.isoformat(), "total": "118.00"},
        )

    def test_a_usd_invoice_carries_the_rate_odoo_booked_and_needs_one(self):
        buyer = self.env["res.partner"].create(
            {"name": "Cliente con RNC", "vat": "101010101", "country_id": self.env.ref("base.do").id}
        )
        move = self._sale([("Consultoría", 100)], buyer)
        move.currency_id = self.env.ref("base.USD")
        with self.assertRaisesRegex(RedirectWarning, "no USD exchange rate"), self.env.cr.savepoint():
            move.action_post()
        move.invoice_currency_rate = 1 / 61.1477
        move.action_post()
        self.assertEqual(json.loads(self._row(move).payload_json)["exchangeRate"], {"rate": "61.1477"})

    def test_a_usd_consumer_invoice_is_refused_before_timbro(self):
        move = self._sale([("Café", 100)])
        move.currency_id = self.env.ref("base.USD")
        move.invoice_currency_rate = 1 / 61.1477
        with self.assertRaisesRegex(UserError, r"Dominican pesos\. Change the invoice currency to DOP\."):
            move.action_post()

    def test_a_correction_reason_over_the_dgii_limit_is_refused_by_the_credit_note_wizard(self):
        move = self._posted_sale()
        self._drain()
        wizard = self.env["account.move.reversal"].with_context(active_model="account.move", active_ids=move.ids)
        with self.assertRaisesRegex(ValidationError, "up to 90 characters"), self.env.cr.savepoint():
            wizard.create({"journal_id": move.journal_id.id, "reason": "x" * 91})
        note = self.env["account.move"].browse(
            wizard.create({"journal_id": move.journal_id.id, "reason": "x" * 90}).refund_moves()["res_id"]
        )
        self.assertEqual((note.l10n_do_adjustment_correction, note.l10n_do_adjustment_reason), ("cancel", "x" * 90))

    def test_the_debit_note_wizard_corrects_the_text_or_the_amounts_never_cancels(self):
        move = self._posted_sale()
        self._drain()
        wizard = self.env["account.debit.note"].with_context(active_model="account.move", active_ids=move.ids)
        corrections = wizard._fields["l10n_do_adjustment_correction"].get_description(self.env)["selection"]
        self.assertEqual([key for key, _label in corrections], ["correct_text", "correct_amounts"])
        with self.assertRaisesRegex(ValidationError, "up to 90 characters"), self.env.cr.savepoint():
            wizard.create({"reason": "x" * 91})
        note = self.env["account.move"].browse(wizard.create({"reason": "Ajuste"}).create_debit()["res_id"])
        self.assertEqual(
            (note.l10n_do_adjustment_correction, note.l10n_do_adjustment_reason), ("correct_amounts", "Ajuste")
        )

    def test_a_sequence_is_recorded_for_the_e_cf_type_chosen_by_name(self):
        self.company._timbro_integration().mode = "live"
        Wizard = self.env["l10n_do_timbro.sequence.record"]
        types = self.env["l10n_latam.document.type"].search(Wizard._fields["document_type_id"].domain)
        self.assertEqual(
            sorted(types.mapped("doc_code_prefix")), [f"E{code}" for code in sorted(SUPPORTED_DOCUMENT_TYPES)]
        )
        Wizard.create(
            {
                "company_id": self.company.id,
                "document_type_id": types.filtered(lambda document_type: document_type.doc_code_prefix == "E45").id,
                "first_number": 1,
                "last_number": 100,
            }
        ).action_record()
        self.assertEqual(
            self.timbro.recorded_sequences,
            [{"sequences": [{"documentType": "E45", "firstNumber": 1, "lastNumber": 100, "expiresOn": None}]}],
        )

    def test_timbro_mode_is_recorded_protected_and_backfilled_from_outbox(self):
        test_move = self._posted_sale()
        self.assertEqual(test_move.timbro_mode, "test")
        with self.assertRaises(AccessError):
            test_move.write({"timbro_mode": "live"})
        self._drain()
        self.assertEqual(test_move.timbro_mode, "test")

        self.timbro.businesses[self.company.vat] = business(rnc=self.company.vat, live={})
        self.company._timbro_switch_to_live()
        live_move = self._posted_sale()
        self.assertEqual(live_move.timbro_mode, "live")
        self._drain()
        self.assertEqual(live_move.timbro_mode, "live")

        # Simulate a pre-migration row missing timbro_mode while its outbox row retains the mode.
        self.env.cr.execute("UPDATE account_move SET timbro_mode = NULL WHERE id = %s", (test_move.id,))
        test_move.invalidate_recordset(["timbro_mode"])
        self.assertFalse(test_move.timbro_mode)
        self.assertEqual(test_move._timbro_effective_mode(), "test")
        self.assertEqual(test_move._l10n_do_dgii_report_eligibility(), ("exclude", "test_mode"))

        migration_path = Path(__file__).parents[1] / "migrations" / "20.0.8.1.0" / "post-migrate.py"
        spec = importlib.util.spec_from_file_location("timbro_post_migrate_20_0_8_1_0", migration_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.migrate(self.env.cr, "20.0.8.0.0")
        test_move.invalidate_recordset(["timbro_mode"])
        self.assertEqual(test_move.timbro_mode, "test")
        self.assertEqual(live_move.timbro_mode, "live")

    def test_dgii_report_eligibility_classifies_timbro_moves_and_passes_others_through(self):
        test_move = self._posted_sale()
        self._drain()
        self.assertEqual(test_move._l10n_do_dgii_report_eligibility(), ("exclude", "test_mode"))

        self.timbro.businesses[self.company.vat] = business(rnc=self.company.vat, live={})
        self.company._timbro_switch_to_live()
        move = self._posted_sale()
        self.assertEqual(move._l10n_do_dgii_report_eligibility(), ("unresolved", "queued"))
        self._drain()
        self.assertEqual(move._l10n_do_dgii_report_eligibility(), ("include", None))

        def set_status(record, status):
            record.sudo().with_context(l10n_do_timbro_internal_projection=True).write({"timbro_invoice_status": status})

        for status in ("accepted", "accepted_with_findings", "imported"):
            set_status(move, status)
            self.assertEqual(move._l10n_do_dgii_report_eligibility(), ("include", None))
        for status in ("rejected", "authority_rejected", "closed"):
            set_status(move, status)
            self.assertEqual(move._l10n_do_dgii_report_eligibility(), ("exclude", status))
        for status in ("queued", "processing", "outcome_unknown", "intervention_required", "blocked"):
            set_status(move, status)
            self.assertEqual(move._l10n_do_dgii_report_eligibility(), ("unresolved", status))
        set_status(move, False)
        self.assertEqual(move._l10n_do_dgii_report_eligibility(), ("unresolved", "pending"))

        # Test mode takes precedence over accepted or pending status.
        move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {"timbro_mode": "test", "timbro_invoice_status": "accepted"}
        )
        self.assertEqual(move._l10n_do_dgii_report_eligibility(), ("exclude", "test_mode"))

        # Unmanaged E-series supplier bill and B-series move pass through to super() when present.
        supplier = self.env["res.partner"].create({"name": "Suplidor E-CF", "vat": "101850043"})
        purchase_journal = self.env["account.journal"].search(
            [("company_id", "=", self.company.id), ("type", "=", "purchase")], limit=1
        )
        purchase_journal.l10n_latam_use_documents = True
        supplier_ecf = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": purchase_journal.id,
                "partner_id": supplier.id,
                "l10n_latam_document_type_id": self.env.ref("l10n_do.ecf_31").id,
                "l10n_latam_document_number": "E310000000099",
                "invoice_line_ids": [Command.create({"name": "Servicio", "quantity": 1, "price_unit": 100})],
            }
        )
        b_bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "journal_id": purchase_journal.id,
                "partner_id": supplier.id,
                "l10n_latam_document_type_id": self.env.ref("l10n_do_fiscal.b01_ncf").id,
                "l10n_latam_document_number": "B0100000001",
                "invoice_line_ids": [Command.create({"name": "Compra", "quantity": 1, "price_unit": 100})],
            }
        )
        self.assertEqual(supplier_ecf._l10n_do_dgii_report_eligibility(), ("include", None))
        self.assertEqual(b_bill._l10n_do_dgii_report_eligibility(), ("include", None))
        # Verify super() delegation works when a base implementation exists (e.g. l10n_do_dgii_reports).
        mro = self.env.registry["account.move"].__mro__
        after_timbro = mro[mro.index(TimbroAccountMove) + 1 :]
        parent_cls = next(
            (cls for cls in after_timbro if "_l10n_do_dgii_report_eligibility" in cls.__dict__),
            FiscalAccountMove,
        )
        with patch.object(
            parent_cls,
            "_l10n_do_dgii_report_eligibility",
            lambda _self: ("exclude", "parent_rule"),
            create=True,
        ):
            self.assertEqual(supplier_ecf._l10n_do_dgii_report_eligibility(), ("exclude", "parent_rule"))
            self.assertEqual(b_bill._l10n_do_dgii_report_eligibility(), ("exclude", "parent_rule"))
            self.assertEqual(test_move._l10n_do_dgii_report_eligibility(), ("exclude", "test_mode"))

    def test_zero_total_credit_note_allowed_only_for_correct_text(self):
        move = self._posted_sale()
        self._drain()
        correct_text_cn = self.env["account.move"].create(
            {
                "move_type": "out_refund",
                "journal_id": move.journal_id.id,
                "partner_id": move.partner_id.id,
                "reversed_entry_id": move.id,
                "l10n_do_adjustment_correction": "correct_text",
                "l10n_do_adjustment_reason": "Corrección de razón social",
                "l10n_latam_document_type_id": self.env.ref("l10n_do.ecf_34").id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Corrección de texto",
                            "quantity": 1,
                            "price_unit": 0.0,
                            "tax_ids": [Command.set(self.tax.ids)],
                        }
                    )
                ],
            }
        )
        correct_text_cn.action_post()
        self.assertEqual(correct_text_cn.state, "posted")

        normal_zero_cn = self.env["account.move"].create(
            {
                "move_type": "out_refund",
                "journal_id": move.journal_id.id,
                "partner_id": move.partner_id.id,
                "reversed_entry_id": move.id,
                "l10n_do_adjustment_correction": "correct_amounts",
                "l10n_do_adjustment_reason": "Ajuste inválido en cero",
                "l10n_latam_document_type_id": self.env.ref("l10n_do.ecf_34").id,
                "invoice_line_ids": [Command.create({"name": "Cero", "quantity": 1, "price_unit": 0.0})],
            }
        )
        with self.assertRaisesRegex(UserError, "zero total"):
            normal_zero_cn.action_post()

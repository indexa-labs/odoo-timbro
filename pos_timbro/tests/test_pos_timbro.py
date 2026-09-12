"""Community Odoo 19 POS and invoice handoff coverage."""

from copy import deepcopy
import os
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import tagged

from odoo.addons.point_of_sale.tests.common import CommonPosTest

SOURCE_TEST_CREDENTIAL = (
    "tmb_sandbox_MDEyMzQ1Njc4OWFiY2RlZg."
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY"
)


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
        cls.company.sudo().with_context(l10n_do_timbro_connection_internal=True).write({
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
            "timbro_credential_parameter": "TIMBRO_TEST_SOURCE_CREDENTIAL",
            "timbro_connection_state": "connected",
            "timbro_fiscal_readiness_state": "ready",
        })
        cls._previous_test_credential = os.environ.get("TIMBRO_TEST_SOURCE_CREDENTIAL")
        os.environ["TIMBRO_TEST_SOURCE_CREDENTIAL"] = SOURCE_TEST_CREDENTIAL
        cls.env["ir.config_parameter"].sudo().set_param(
            "l10n_do_timbro.installation_id", "odoo-test-installation"
        )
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

    @classmethod
    def tearDownClass(cls):
        if cls._previous_test_credential is None:
            os.environ.pop("TIMBRO_TEST_SOURCE_CREDENTIAL", None)
        else:
            os.environ["TIMBRO_TEST_SOURCE_CREDENTIAL"] = cls._previous_test_credential
        super().tearDownClass()

    def _open_session(self):
        self.config.open_ui()
        session = self.config.current_session_id
        session.set_opening_control(0, None)
        self.assertEqual(session.state, "opened")
        return session

    def _enable_checkout(self):
        checkout_method = self.bank_payment_method.copy(default={
            "name": "Timbro Checkout",
            "timbro_checkout_dedicated": True,
        })
        self.config.write({
            "payment_method_ids": [(4, checkout_method.id)],
            "checkout_enabled": True,
            "checkout_api_origin": "https://api.timbro.example",
            "checkout_merchant_account_id": "merchant_account_test",
            "checkout_api_credential_env": "TIMBRO_ODOO_TEST_CREDENTIAL",
            "checkout_environment": "test",
            "checkout_payment_method_id": checkout_method.id,
            "checkout_allow_tips": False,
        })
        return checkout_method

    def _draft_checkout_order(self, *, taxes=None, discount=0, price_unit=100, qty=1):
        self._enable_checkout()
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
        order = self.env["pos.order"].create({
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
        })
        line = self.env["pos.order.line"].create({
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
        })
        order._compute_prices()
        return order, line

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

    def test_checkout_durable_records_have_company_rules(self):
        for xmlid in (
            "pos_timbro.rule_checkout_attempt_company",
            "pos_timbro.rule_checkout_allocation_company",
            "pos_timbro.rule_fiscal_reference_outbox_company",
            "pos_timbro.rule_checkout_refund_company",
        ):
            self.assertIn("company_ids", self.env.ref(xmlid).domain_force)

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
        self.assertEqual(
            order.account_move._timbro_snapshot()["payment_allocations"],
            [{"method": "1", "amount": "118.00"}],
        )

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

    def test_checkout_snapshot_preserves_discount_product_and_opaque_source_version(self):
        self.product.product_tmpl_id.write({
            "public_description": "<p>Café dominicano de origen</p>",
            "timbro_checkout_image_url": "https://cdn.example.test/products/cafe.png",
        })
        self.product.default_code = "CAFE-001"
        order, line = self._draft_checkout_order(discount=10)

        snapshot = order._timbro_checkout_snapshot("checkout-opaque-version")

        self.assertEqual(snapshot["source"]["version"], "checkout-opaque-version")
        self.assertIn("odoo-test-installation", snapshot["source"]["id"])
        self.assertIn("company:%s" % self.company.id, snapshot["source"]["id"])
        self.assertIn(order.uuid, snapshot["source"]["id"])
        self.assertNotIn(fields.Datetime.to_string(order.write_date), snapshot["source"]["version"])
        self.assertEqual(snapshot["items"][0]["id"], "odoo-pos-line:%s" % line.uuid)
        self.assertEqual(snapshot["items"][0]["unit_price"], "90.0000")
        self.assertEqual(snapshot["items"][0]["product"]["sku"], "CAFE-001")
        self.assertEqual(snapshot["items"][0]["product"]["description"], "Café dominicano de origen")
        self.assertEqual(
            snapshot["items"][0]["product"]["image_url"],
            "https://cdn.example.test/products/cafe.png",
        )
        self.assertEqual(snapshot["totals"], {
            "net": "90.00",
            "tax": "16.20",
            "legal_tip": "0.00",
            "non_billable": "0.00",
            "total": "106.20",
        })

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

    def test_checkout_snapshot_requires_connector_installation_identity(self):
        order, _line = self._draft_checkout_order()
        parameters = self.env["ir.config_parameter"].sudo()
        parameters.search([
            ("key", "=", "l10n_do_timbro.installation_id")
        ]).unlink()

        with self.assertRaisesRegex(UserError, "Connect this Odoo installation"):
            order._timbro_checkout_snapshot("checkout-after-neutralization")

    def test_checkout_reservation_rejects_an_existing_odoo_tender(self):
        order, _line = self._draft_checkout_order()
        self.env["pos.payment"].create({
            "pos_order_id": order.id,
            "amount": 10,
            "payment_method_id": self.e2e_cash_payment_method.id,
        })
        with self.assertRaisesRegex(UserError, "ya tiene pagos"):
            self.env["pos_timbro.checkout_attempt"]._create_for_order(order)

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

    def _fiscal_reference_row(self):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        move = self.env["account.move"].create({
            "move_type": "out_invoice",
            "company_id": self.company.id,
            "currency_id": self.dop.id,
            "journal_id": self.sale_journal.id,
            "partner_id": self.anonymous.id,
            "l10n_latam_document_type_id": self.env.ref("l10n_do_timbro.l10n_do_document_type_e32").id,
        })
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
        row = self.env["pos_timbro.fiscal_reference_outbox"].sudo().with_context(
            pos_timbro_internal_callback=True,
        ).create({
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
        })
        return row, {
            "object": "payment",
            "id": "payment_test_1",
            "status": "succeeded",
            "source": {"id": attempt.source_id, "version": attempt.source_version},
            "sale": attempt.sale_json,
            "amount": {"currency": self.dop.name, "minorUnits": int(attempt.amount * 100)},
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
        response["amount"]["minorUnits"] += 1

        class FakeClient:
            def attach_fiscal_document(self, payment_id, request, idempotency_key):
                return response

        with patch.object(type(row), "_client", autospec=True, return_value=FakeClient()):
            row._process_claimed()
        row.invalidate_recordset()
        self.assertEqual(row.state, "blocked")
        self.assertEqual(row.last_error_code, "checkout_payment_amount_conflict")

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
            "allocations": [{
                "id": "checkout-allocation-e2e",
                "amount": {"currency": self.dop.name, "minorUnits": 11800},
                "paymentMethodSummary": {"kind": "card"},
            }],
        }
        attempt.with_context(timbro_checkout_internal=True).write({
            "payment_id": "payment-e2e",
            "payment_status": "succeeded",
            "payment_projection": normalized,
            "state": "reconciling",
            "locked": True,
        })
        attempt.invalidate_recordset()
        order.invalidate_recordset()
        attempt._apply_succeeded(normalized)
        attempt.with_context(timbro_checkout_internal=True).write({
            "state": "succeeded", "locked": False,
        })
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
        self.assertEqual(self.env["pos_timbro.fiscal_reference_outbox"].sudo().search_count([
            ("move_id", "=", move.id),
        ]), 0)

        class FakeClient:
            def issue(self, payload):
                return projection

            def get(self, operation_id):
                if operation_id != "operation-checkout-e2e":
                    raise AssertionError(operation_id)
                return projection

        fiscal_row.sudo().with_context(timbro_internal_outbox=True).write({
            "state": "processing", "lease_token": "fiscal-e2e-lease",
        })
        with patch.object(type(fiscal_row), "_client", return_value=FakeClient()):
            fiscal_row._process_claimed()
        callback = self.env["pos_timbro.fiscal_reference_outbox"].sudo().search([
            ("move_id", "=", move.id),
        ])
        self.assertEqual(len(callback), 1)
        self.assertEqual(callback.fiscal_document_revision, 4)
        self.assertEqual(callback.accepted_at, projection["accepted_at"])
        self.assertEqual(move.timbro_accepted_at, projection["accepted_at"])

        # A repeated accepted projection is harmless and cannot create a
        # second durable callback for the same immutable operation.
        fiscal_row.with_context(timbro_internal_outbox=True)._apply_projection(projection)
        self.assertEqual(self.env["pos_timbro.fiscal_reference_outbox"].sudo().search_count([
            ("move_id", "=", move.id),
        ]), 1)

    def test_checkout_configuration_requires_enabled_method_and_tip_product(self):
        method = self.bank_payment_method.copy(default={
            "name": "Checkout fuera del POS",
            "timbro_checkout_dedicated": True,
        })
        with (
            self.assertRaisesRegex(ValidationError, "habilitado en esta configuración"),
            self.env.cr.savepoint(),
        ):
            self.config.write({
                "checkout_enabled": True,
                "checkout_api_origin": "https://api.timbro.example",
                "checkout_merchant_account_id": "merchant_account_test",
                "checkout_api_credential_env": "TIMBRO_ODOO_TEST_CREDENTIAL",
                "checkout_payment_method_id": method.id,
                "checkout_allow_tips": False,
            })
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
        legal_tip = self.env["account.tax"].create({
            "name": "POS Timbro propina legal centavos",
            "amount": 10,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "company_id": self.company.id,
            "tax_group_id": self.tax_group.id,
            "timbro_additional_tax": "legal_tip",
        })
        taxes = self.tax | legal_tip
        order, _line = self._draft_checkout_order(taxes=taxes, price_unit=0.05)
        computed = taxes.compute_all(
            0.05, self.dop, 1, product=self.product, partner=self.anonymous
        )
        self.env["pos.order.line"].create({
            "name": "Segunda línea de centavos",
            "full_product_name": self.product.display_name,
            "product_id": self.product.id,
            "qty": 1,
            "price_unit": 0.05,
            "price_subtotal": computed["total_excluded"],
            "price_subtotal_incl": computed["total_included"],
            "order_id": order.id,
            "tax_ids": [(6, 0, taxes.ids)],
        })
        order._compute_prices()
        with self.assertRaisesRegex(UserError, "redondeo de la propina legal"):
            order._timbro_checkout_snapshot("checkout-rounding-version")

    def test_checkout_snapshot_separates_legal_tip_and_non_billable_payable_money(self):
        legal_tip = self.env["account.tax"].create({
            "name": "POS Timbro propina legal",
            "amount": 10,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "company_id": self.company.id,
            "tax_group_id": self.tax_group.id,
            "timbro_additional_tax": "legal_tip",
        })
        order, _line = self._draft_checkout_order(taxes=self.tax | legal_tip, discount=10)
        non_billable = self.env["account.tax"].create({
            "name": "POS Timbro no facturable",
            "amount": 0,
            "amount_type": "percent",
            "type_tax_use": "sale",
            "company_id": self.company.id,
            "tax_group_id": self.tax_group.id,
            "timbro_tax_treatment": "non_billable",
        })
        computed = non_billable.compute_all(5, self.dop, 1, product=self.product, partner=self.anonymous)
        self.env["pos.order.line"].create({
            "name": "Bolsa no facturable",
            "full_product_name": "Bolsa no facturable",
            "product_id": self.product.id,
            "qty": 1,
            "price_unit": 5,
            "price_subtotal": computed["total_excluded"],
            "price_subtotal_incl": computed["total_included"],
            "order_id": order.id,
            "tax_ids": [(6, 0, non_billable.ids)],
        })
        order._compute_prices()

        snapshot = order._timbro_checkout_snapshot("checkout-totals-version")

        self.assertEqual(snapshot["totals"], {
            "net": "90.00",
            "tax": "16.20",
            "legal_tip": "9.00",
            "non_billable": "5.00",
            "total": "120.20",
        })
        self.assertEqual(snapshot["items"][1]["tax_kind"], "non_billable")

    def test_checkout_creates_company_scoped_foreign_partner_without_guessing_country(self):
        order, _line = self._draft_checkout_order()
        partner = order._timbro_checkout_partner_for_recipient({
            "type": "consumer",
            "buyer": {
                "identityKind": "foreign",
                "foreignId": "PASSPORT-42",
                "legalName": "Visitor Example",
                "email": "visitor@example.com",
                "address": "42 Example Street",
            },
        })
        self.assertEqual(partner.company_id, self.company)
        self.assertFalse(partner.country_id)
        self.assertEqual(partner.vat, "PASSPORT-42")
        self.assertEqual(partner.timbro_fiscal_identity_kind, "foreign")
        order.partner_id = partner
        snapshot = order._timbro_checkout_snapshot("checkout-foreign-version")
        self.assertEqual(snapshot["buyer"]["identity_kind"], "foreign")

    def test_checkout_retained_recipient_is_the_fiscal_snapshot_authority(self):
        move = self.env["account.move"].create({
            "move_type": "out_invoice",
            "company_id": self.company.id,
            "currency_id": self.dop.id,
            "journal_id": self.sale_journal.id,
            "partner_id": self.anonymous.id,
            "l10n_latam_document_type_id": self.env.ref(
                "l10n_do_timbro.l10n_do_document_type_e32"
            ).id,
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
            "invoice_line_ids": [(0, 0, {
                "name": "Coffee",
                "account_id": self.company_data["default_account_revenue"].id,
                "quantity": 1,
                "price_unit": 100,
                "tax_ids": [(6, 0, self.tax.ids)],
            })],
        })
        snapshot = move._timbro_snapshot()
        self.assertEqual(snapshot["buyer"], {
            "identity_kind": "foreign",
            "foreign_identifier": "PASSPORT-42",
            "legal_name": "Visitor Example",
        })

    def test_checkout_product_image_rejects_local_or_credentialed_urls(self):
        with self.assertRaises(ValidationError):
            self.product.product_tmpl_id.timbro_checkout_image_url = "https://127.0.0.1/private.png"
        with self.assertRaises(ValidationError):
            self.product.product_tmpl_id.timbro_checkout_image_url = "https://user:secret@cdn.example/image.png"

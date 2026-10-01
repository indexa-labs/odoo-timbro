"""Community Odoo tests for native POS refunds and durable Checkout recovery."""

import json
from decimal import Decimal
from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import tagged

from .test_pos_timbro import PosTimbroTests


@tagged("post_install", "-at_install")
class PosTimbroRefundTests(PosTimbroTests):
    def _accepted_original(self):
        self._enable_checkout()
        session = self._open_session()
        self.pos_session = session
        self.currency = session.currency_id
        self.pricelist = self.config.pricelist_id
        order_data = self._ui_order_data("timbro-refund-original-0001")
        customer = self.env["res.partner"].create(
            {
                "name": "Refund customer",
                "vat": "131793916",
                "company_id": self.company.id,
            }
        )
        order_data.update({"partner_id": customer.id, "timbro_document_code": "31"})
        result = self.env["pos.order"].sync_from_ui([order_data])
        order = self.env["pos.order"].browse(result["pos.order"][0]["id"])
        move = order.account_move
        move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_operation_id": "123e4567-e89b-12d3-a456-426614174000",
                "timbro_operation_status": "accepted",
                "timbro_source_id": "source_original_refund_test",
                "timbro_source_version": "v1",
                "timbro_fiscal_number": "E310000000777",
                "timbro_accepted_at": "2026-09-11T07:00:00Z",
                "timbro_signed_document_artifact_id": "xml_artifact_refund_original_test",
            }
        )
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.timbro_operation_status, "accepted")
        self.assertTrue(
            order._timbro_has_accepted_fiscal_identity(),
            {
                "order_source_id": order.timbro_source_id,
                "move_source_id": move.timbro_source_id,
                "move_source_version": move.timbro_source_version,
                "move_operation_id": move.timbro_operation_id,
                "move_status": move.timbro_operation_status,
                "move_number": move.timbro_fiscal_number,
                "move_accepted_at": move.timbro_accepted_at,
                "move_signed_artifact": move.timbro_signed_document_artifact_id,
            },
        )
        attempt = self.env["pos_timbro.checkout_attempt"].create(
            {
                "order_id": order.id,
                "environment": "test",
                "state": "succeeded",
                "payment_status": "succeeded",
                "payment_id": "payment_0123456789abcdefghjkmnpq",
                "source_id": "odoo:company:1:pos.order:refund-test",
                "source_version": "checkout-refund-test",
                "source_hash": "a" * 64,
                "request_json": {"sale": {"reference": "ORDER-REFUND-1"}},
                "sale_json": {"reference": "ORDER-REFUND-1"},
                "amount": order.amount_total,
                "idempotency_key": "checkout-refund-test-key",
                "locked": False,
            }
        )
        self.env["pos_timbro.checkout_allocation"].sudo().create(
            {
                "attempt_id": attempt.id,
                "allocation_id": "allocation_refund_test",
                "amount": order.amount_total,
                "payment_method_summary": {"type": "card", "brand": "visa"},
            }
        )
        return order, attempt

    def _accepted_checkout_original_with_tip(self):
        tip_product = self.env["product.product"].create(
            {
                "name": "Propina voluntaria para devolución",
                "available_in_pos": True,
                "sale_ok": True,
                "company_id": self.company.id,
                "taxes_id": [(6, 0, [])],
                "supplier_taxes_id": [(6, 0, [])],
            }
        )
        # Select the native Odoo tip product before opening the POS session.
        self.config.write({"tip_product_id": tip_product.id})
        self.config.flush_recordset(["tip_product_id"])
        self.config.invalidate_recordset(["tip_product_id"])
        self.assertEqual(self.config.tip_product_id, tip_product)
        order, _line = self._draft_checkout_order()
        self.config.invalidate_recordset(["tip_product_id"])
        self.assertEqual(self.config.tip_product_id, tip_product)
        self.config.write({"checkout_allow_tips": True})
        order.with_context(timbro_checkout_internal=True).write({"to_invoice": True})
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(order)
        normalized = {
            "status": "succeeded",
            "fiscalRecipient": {
                "revision": 1,
                "type": "consumer",
                "buyer": None,
                "governmentEligibility": None,
            },
            "voluntaryTip": {"minorUnits": 1000},
            "allocations": [
                {
                    "id": "checkout-allocation-with-tip",
                    "amount": {"currency": self.dop.name, "minorUnits": 12800},
                    "paymentMethodSummary": {"kind": "card"},
                }
            ],
        }
        attempt.with_context(timbro_checkout_internal=True).write(
            {
                "payment_id": "payment_checkout_with_tip",
                "payment_status": "succeeded",
                "payment_projection": normalized,
                "state": "reconciling",
                "locked": True,
            }
        )
        attempt._apply_succeeded(normalized)
        attempt.with_context(timbro_checkout_internal=True).write(
            {
                "state": "succeeded",
                "locked": False,
            }
        )
        order.invalidate_recordset()
        accepted_projection = {
            "timbro_operation_id": "223e4567-e89b-12d3-a456-426614174000",
            "timbro_operation_status": "accepted",
            "timbro_source_id": attempt.source_id,
            "timbro_source_version": attempt.source_version,
            "timbro_fiscal_number": "E320000000777",
            "timbro_accepted_at": "2026-09-11T07:01:00Z",
            "timbro_signed_document_artifact_id": "xml_artifact_checkout_tip_original_test",
        }
        # This fixture represents the invoice-backed route, so the fiscal source
        # belongs to the native account.move rather than a direct POS receipt.
        order.account_move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(accepted_projection)
        self.assertTrue(order._timbro_has_accepted_fiscal_identity())
        return order, attempt

    def _native_refund(self, original, *, partial=False, tender="checkout"):
        refund_order = original._refund()
        if partial:
            line = refund_order.lines.filtered("refunded_orderline_id")[:1]
            line.with_context(timbro_checkout_internal=True).write({"qty": line.qty / 2})
            refund_order._compute_prices()
        return self._pay_and_invoice_refund(refund_order, tender=tender)

    def _refund_resource(self, refund, *, status="succeeded", provider=None, fiscal=None):
        refund_value = refund.request_json["amount"]["value"]
        allocation_id = refund.request_json["allocationIds"][0]
        return {
            "id": "refund_0123456789abcdefghjkmnpq",
            "object": "refund",
            "paymentId": refund.payment_id,
            "source": {"id": refund.source_id, "version": refund.source_version},
            "refundReference": refund.request_json["refundReference"],
            "amount": {"currency": refund.currency_id.name, "value": refund_value},
            "allocationIds": [allocation_id],
            "allocationAmounts": [
                {
                    "id": allocation_id,
                    "amount": {"currency": refund.currency_id.name, "value": refund_value},
                }
            ],
            "kind": refund.kind,
            "status": status,
            "providerOutcome": provider or {"status": status},
            "fiscalCoordination": fiscal or {"status": "pending"},
            "webhookEvents": [],
            "createdAt": "2026-09-11T07:01:00Z",
            "updatedAt": "2026-09-11T07:01:00Z",
        }

    def test_full_and_partial_refunds_use_native_lines_and_exhaust_balance(self):
        original, attempt = self._accepted_original()
        partial_order = self._native_refund(original, partial=True)
        refunds = self.env["pos_timbro.checkout_refund"]
        partial = refunds._create_for_attempt(attempt, partial_order)
        self.assertEqual(partial.kind, "partial")
        self.assertEqual(partial.refund_order_id, partial_order)
        self.assertEqual(partial.refund_move_id, partial_order.account_move)
        self.assertEqual(partial.request_json["amount"]["value"], format(abs(partial_order.amount_total), ".2f"))
        self.assertEqual(partial.request_json["allocationIds"], ["allocation_refund_test"])
        self.assertEqual(
            self.env["pos_timbro.checkout_refund"].search_count(
                [
                    ("refund_order_id", "=", partial_order.id),
                ]
            ),
            1,
        )
        with self.assertRaises(ValidationError):
            refunds._create_for_attempt(attempt, original.amount_total)

    def test_full_native_refund_uses_the_generated_credit_note(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        self.assertEqual(refund.kind, "full")
        self.assertEqual(refund.amount, abs(refund_order.amount_total))
        self.assertEqual(refund.refund_move_id.move_type, "out_refund")
        self.assertEqual(refund.refund_move_id.reversed_entry_id, original.account_move)
        self.assertEqual(refund.refund_move_id.timbro_adjustment_correction, "cancel")
        self.assertEqual(
            refund.request_json["refundReference"],
            "source_"
            + __import__("hashlib")
            .sha256(
                json.dumps(
                    {"id": refund.source_id, "version": refund.source_version},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            )
            .hexdigest(),
        )
        self.assertNotIn("merchantReference", refund.request_json)
        self.assertNotIn("reference", refund.request_json)

    def test_caller_refund_reference_is_the_request_identity_without_a_second_wire_label(self):
        original, attempt = self._accepted_original()
        refund_order = original._refund()
        line = refund_order.lines.filtered("refunded_orderline_id")[:1]
        line.with_context(timbro_checkout_internal=True).write({"qty": line.qty / 2})
        refund_order._compute_prices()
        with patch.object(type(refund_order), "_timbro_queue_checkout_refund", return_value=None):
            self._pay_and_invoice_refund(refund_order, tender="checkout")
        caller_reference = "MERCHANT-REFUND-42"
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(
            attempt, refund_order, reference=caller_reference
        )
        self.assertEqual(refund.request_json["refundReference"], caller_reference)
        self.assertEqual(refund.reference, caller_reference)
        self.assertNotIn("merchantReference", refund.request_json)

    def test_retry_migrates_a_persisted_minor_unit_refund_command_before_posting(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        request = dict(refund.request_json)
        amount = request["amount"]
        minor_units = int(Decimal(amount["value"]) * (Decimal(10) ** refund.currency_id.decimal_places))
        legacy_reference = "POS-REFUND-LEGACY"
        request.pop("refundReference")
        request.pop("merchantReference", None)
        request["reference"] = legacy_reference
        request["amount"] = {"currency": amount["currency"], "minorUnits": minor_units}
        refund.write({"request_json": request, "reference": legacy_reference})

        class FakeClient:
            def __init__(self):
                self.created = None

            def list_refunds(self, **_kwargs):
                return {"data": []}

            def create_refund(self, command, idempotency_key):
                self.created = (command, idempotency_key)
                return {"id": "refund_after_minor_unit_migration"}

            def get_refund(self, _refund_id):
                return {"id": "refund_after_minor_unit_migration"}

        client = FakeClient()
        with (
            patch.object(type(refund), "_client", return_value=client),
            patch.object(type(refund), "_refresh_from_refund", return_value={}),
        ):
            refund.action_process()

        command, key = client.created
        self.assertEqual(key, refund.idempotency_key)
        self.assertEqual(
            command["amount"], {"currency": refund.currency_id.name, "value": format(refund.amount, ".2f")}
        )
        self.assertEqual(refund.request_json, command)
        self.assertEqual(command["source"], {"id": refund.source_id, "version": refund.source_version})
        self.assertEqual(
            command["refundReference"],
            "source_"
            + __import__("hashlib")
            .sha256(json.dumps(command["source"], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            .hexdigest(),
        )
        self.assertNotIn("merchantReference", command)
        self.assertNotIn("reference", command)
        self.assertEqual(refund.reference, legacy_reference)

    def test_retry_migrates_a_persisted_decimal_refund_identity_without_rewriting_it(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        request = dict(refund.request_json)
        old_identity = "POS-REFUND-DECIMAL"
        request.pop("refundReference")
        request["reference"] = old_identity
        refund.write({"request_json": request, "reference": old_identity})

        migrated = refund._migrate_persisted_request()
        self.assertEqual(migrated["refundReference"], old_identity)
        self.assertEqual(migrated["amount"], request["amount"])
        self.assertNotIn("reference", migrated)
        self.assertNotIn("merchantReference", migrated)
        self.assertEqual(refund.reference, old_identity)

    def test_retrieving_a_known_refund_migrates_its_decimal_identity_before_validation(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        old_identity = "POS-REFUND-RECOVERY"
        resource = self._refund_resource(refund, status="processing")
        resource["providerOutcome"]["status"] = "pending"
        resource["id"] = "refund_known_decimal_identity"
        resource["refundReference"] = old_identity
        request = dict(refund.request_json)
        request.pop("refundReference")
        request["reference"] = old_identity
        refund.write(
            {
                "request_json": request,
                "reference": old_identity,
                "refund_id": resource["id"],
            }
        )

        class FakeClient:
            def __init__(self):
                self.get_ids = []

            def get_refund(self, refund_id):
                self.get_ids.append(refund_id)
                return resource

            def list_refunds(self, **_kwargs):
                raise AssertionError("an existing Refund must be retrieved by ID")

            def create_refund(self, *_args):
                raise AssertionError("an existing Refund must not be created again")

        client = FakeClient()
        with patch.object(type(refund), "_client", return_value=client):
            refund.action_process()

        self.assertEqual(client.get_ids, [resource["id"]])
        self.assertEqual(refund.request_json["refundReference"], old_identity)
        self.assertNotIn("reference", refund.request_json)
        self.assertEqual(refund.payment_refund_status, "processing")

    def test_historical_merchant_label_is_checked_only_when_distinct_from_request_identity(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        native_label = "POS-REFUND-HISTORICAL"
        request = dict(refund.request_json)
        request.pop("refundReference")
        request["reference"] = native_label
        amount = request["amount"]
        minor_units = int(Decimal(amount["value"]) * (Decimal(10) ** refund.currency_id.decimal_places))
        request["amount"] = {"currency": amount["currency"], "minorUnits": minor_units}
        refund.write({"request_json": request, "reference": native_label})
        refund._migrate_persisted_request()

        resource = self._refund_resource(refund)
        resource["merchantReference"] = native_label
        refund._validate_refund_resource(resource)
        resource["merchantReference"] = "DIFFERENT-HISTORICAL-LABEL"
        with self.assertRaises(ValidationError):
            refund._validate_refund_resource(resource)

    def test_refund_resource_migration_accepts_an_already_created_legacy_resource(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        resource = self._refund_resource(refund)
        resource["reference"] = f"legacy_refund:{resource['id']}"
        resource["legacyReference"] = refund.reference
        resource.pop("refundReference")
        refund._validate_refund_resource(resource)

    def test_original_not_issued_blocks_reservation(self):
        original, attempt = self._accepted_original()
        original.account_move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_operation_status": "queued",
            }
        )
        refund_order = original._refund()
        with self.assertRaises(UserError):
            self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)

    def test_provider_success_is_payment_succeeded_until_native_e34_is_accepted(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        resource = self._refund_resource(
            refund,
            provider={
                "status": "succeeded",
                "reference": "provider-1",
                "reasonCode": "provider-settled",
                "attemptId": "refund_attempt_0123456789abcdefghjkmnpq",
            },
        )
        refund._refresh_from_refund(resource)
        self.assertEqual(refund.payment_refund_status, "succeeded")
        self.assertEqual(refund.state, "payment_succeeded")
        self.assertNotEqual(refund.payment_refund_status, refund.fiscal_status)
        self.assertEqual(
            refund.allocation_amounts[0]["amount"],
            {
                "currency": refund.currency_id.name,
                "minorUnits": int(Decimal(resource["allocationAmounts"][0]["amount"]["value"]) * 100),
            },
        )
        self.assertEqual(refund.provider_reason_code, "provider-settled")
        self.assertEqual(refund.provider_attempt_id, "refund_attempt_0123456789abcdefghjkmnpq")

    def test_provider_and_fiscal_acceptance_are_both_required_for_completed(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        refund._refresh_from_refund(
            self._refund_resource(
                refund,
                fiscal={
                    "status": "accepted",
                    "timbroFiscalDocumentId": "323e4567-e89b-12d3-a456-426614174000",
                    "eNcf": "E3400000001",
                    "acceptedAt": "2026-09-11T07:02:00Z",
                },
            )
        )
        self.assertEqual(refund.payment_refund_status, "succeeded")
        self.assertEqual(refund.fiscal_status, "accepted")
        self.assertEqual(refund.timbro_fiscal_document_id, "323e4567-e89b-12d3-a456-426614174000")
        self.assertEqual(refund.fiscal_e_ncf, "E3400000001")
        self.assertEqual(refund.fiscal_accepted_at, "2026-09-11T07:02:00Z")
        self.assertEqual(refund.state, "completed")

    def test_accepted_fiscal_coordination_requires_authoritative_evidence(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        with self.assertRaisesRegex(ValidationError, "sin la identidad"):
            refund._refresh_from_refund(
                self._refund_resource(
                    refund,
                    fiscal={"status": "accepted"},
                )
            )

    def test_accepted_fiscal_coordination_identity_is_immutable(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        accepted = self._refund_resource(
            refund,
            fiscal={
                "status": "accepted",
                "timbroFiscalDocumentId": "323e4567-e89b-12d3-a456-426614174000",
                "eNcf": "E3400000001",
                "acceptedAt": "2026-09-11T07:02:00Z",
            },
        )
        refund._refresh_from_refund(accepted)
        changed = dict(accepted)
        changed["fiscalCoordination"] = dict(
            accepted["fiscalCoordination"],
            eNcf="E3400000002",
        )
        with self.assertRaisesRegex(ValidationError, "inmutable"):
            refund._refresh_from_refund(changed)
        self.assertEqual(refund.fiscal_e_ncf, "E3400000001")

    def test_refund_rejects_allocation_amounts_that_do_not_equal_total(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        resource = self._refund_resource(refund)
        value = Decimal(resource["allocationAmounts"][0]["amount"]["value"])
        resource["allocationAmounts"][0]["amount"]["value"] = format(value - Decimal("0.01"), ".2f")
        with self.assertRaisesRegex(ValidationError, "no suman"):
            refund._refresh_from_refund(resource)

    def test_neutralized_refund_without_gateway_id_cannot_restart(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        refund.write({"state": "blocked", "refund_id": False})
        projection = refund.action_process()
        self.assertEqual(refund.state, "blocked")
        self.assertEqual(projection["state"], "blocked")
        self.assertFalse(refund.last_attempt_at)

    def test_duplicate_recovery_preserves_native_refund_identity(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        self.assertEqual(refund.refund_order_id, refund_order)
        self.assertEqual(
            refund.request_json["source"],
            {
                "id": refund.source_id,
                "version": refund.source_version,
            },
        )
        self.assertTrue(refund.idempotency_key)
        duplicate = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        self.assertEqual(duplicate, refund)

    def test_cash_refund_never_creates_or_reserves_a_gateway_refund(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True, tender="cash")
        self.assertFalse(
            self.env["pos_timbro.checkout_refund"].search(
                [
                    ("refund_order_id", "=", refund_order.id),
                ]
            )
        )
        with self.assertRaisesRegex(ValidationError, "método dedicado"):
            self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)

    def test_second_refund_that_exhausts_balance_cancels_fiscally(self):
        original, attempt = self._accepted_original()
        first_order = self._native_refund(original, partial=True)
        first = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, first_order)
        self.assertEqual(first.kind, "partial")
        second_order = self._native_refund(original)
        second = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, second_order)
        self.assertEqual(second.kind, "partial")
        self.assertEqual(second.refund_move_id.timbro_adjustment_correction, "cancel")

    def test_mixed_item_and_voluntary_tip_refund_issues_e34_without_tip(self):
        original, _attempt = self._accepted_checkout_original_with_tip()
        refund_order = self._native_refund(original)
        refund = refund_order.checkout_refund_id
        self.assertTrue(refund.fiscal_required)
        self.assertEqual(refund.refund_move_id.l10n_latam_document_type_id.code, "34")
        self.assertEqual(refund.refund_move_id.timbro_adjustment_correction, "cancel")
        snapshot = refund.refund_move_id._timbro_snapshot()
        self.assertEqual(len(snapshot["lines"]), 1)
        self.assertEqual(snapshot["amount_total"], 118)
        request = refund.refund_move_id._timbro_issue_request()
        self.assertEqual(len(request["document"]["snapshot"]["lines"]), 1)

    def test_tip_only_checkout_refund_completes_without_e34(self):
        original, _attempt = self._accepted_checkout_original_with_tip()
        refund_order = original._refund()
        refund_order.lines.filtered(lambda line: not line.timbro_checkout_tip).with_context(
            timbro_checkout_internal=True
        ).unlink()
        refund_order._compute_prices()
        self._pay_and_invoice_refund(refund_order, tender="checkout")
        refund = refund_order.checkout_refund_id
        self.assertFalse(refund.fiscal_required)
        self.assertFalse(refund.refund_move_id.l10n_latam_document_type_id)
        self.assertFalse(
            self.env["l10n_do_timbro.outbox"]
            .sudo()
            .search(
                [
                    ("move_id", "=", refund.refund_move_id.id),
                ]
            )
        )
        resource = self._refund_resource(
            refund,
            fiscal={"status": "not_requested"},
        )
        resource["id"] = "refund_tip_only"
        refund._refresh_from_refund(resource)
        self.assertEqual(refund.state, "completed")
        self.assertEqual(refund.fiscal_status, "not_requested")

    def test_mixed_checkout_and_cash_refund_is_rejected_before_posting(self):
        original, _attempt = self._accepted_original()
        refund_order = original._refund()
        half = refund_order.amount_total / 2
        for method, amount in (
            (self.config.checkout_payment_method_id, half),
            (self.e2e_cash_payment_method, refund_order.amount_total - half),
        ):
            self.env["pos.payment"].with_context(timbro_checkout_internal=True).create(
                {
                    "name": "Mixed native refund",
                    "pos_order_id": refund_order.id,
                    "amount": amount,
                    "payment_method_id": method.id,
                    "payment_date": refund_order.date_order,
                }
            )
        refund_order.amount_paid = refund_order._compute_amount_paid()
        with self.assertRaisesRegex(ValidationError, "no puede mezclar Checkout"):
            refund_order.action_pos_order_paid()

    def test_partial_refund_whose_itbis_timbro_cannot_reconcile_is_held_after_payout(self):
        included = self.tax.copy({"name": "POS Timbro ITBIS 18 incluido", "price_include_override": "tax_included"})
        self._enable_checkout()
        self.pos_session = self._open_session()
        self.currency = self.pos_session.currency_id
        self.pricelist = self.config.pricelist_id
        order_data = self._ui_order_data("timbro-included-refund-0001")
        order_data["lines"][0][2].update(
            {
                "qty": 2,
                "price_unit": 100,
                "price_subtotal": 169.49,
                "price_subtotal_incl": 200,
                "tax_ids": [(6, 0, included.ids)],
            }
        )
        order_data.update({"amount_paid": 200, "amount_tax": 30.51, "amount_total": 200})
        order_data["payment_ids"][0][2]["amount"] = 200
        result = self.env["pos.order"].sync_from_ui([order_data])
        sale = self.env["pos.order"].browse(result["pos.order"][0]["id"])
        sale_row = self.env["l10n_do_timbro.outbox"].sudo().search([("move_id", "=", sale.account_move.id)])
        self.assertEqual(sale_row.state, "pending")
        self.assertEqual(json.loads(sale_row.payload_json)["document"]["snapshot"]["tax_inclusive_amounts"], "1")
        sale.account_move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_operation_id": "323e4567-e89b-12d3-a456-426614174000",
                "timbro_operation_status": "accepted",
                "timbro_source_id": "source_included_tax_refund_test",
                "timbro_source_version": "v1",
                "timbro_fiscal_number": "E320000000778",
                "timbro_accepted_at": "2026-09-11T07:02:00Z",
                "timbro_signed_document_artifact_id": "xml_artifact_included_tax_refund_test",
            }
        )
        self.assertTrue(sale._timbro_has_accepted_fiscal_identity())

        refund_order = self._native_refund(sale, partial=True, tender="cash")
        move = refund_order.account_move
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.l10n_latam_document_type_id.code, "34")
        self.assertEqual(move.timbro_operation_status, "blocked")
        row = self.env["l10n_do_timbro.outbox"].sudo().search([("move_id", "=", move.id)])
        self.assertEqual(row.state, "blocked")
        self.assertEqual(row.last_error_code, "fiscal_totals_mismatch")
        self.assertEqual(refund_order.timbro_fiscal_state, "action_required")

    def _pay_and_invoice_refund(self, refund_order, *, tender):
        payment_method = (
            self.config.checkout_payment_method_id
            if tender == "checkout"
            else self.config.payment_method_ids.filtered(lambda method: method.type == "cash")[:1]
        )
        self.env["pos.payment"].with_context(timbro_checkout_internal=True).create(
            {
                "name": "Native refund",
                "pos_order_id": refund_order.id,
                "amount": refund_order.amount_total,
                "payment_method_id": payment_method.id,
                "payment_date": refund_order.date_order,
            }
        )
        refund_order.amount_paid = refund_order._compute_amount_paid()
        refund_order.action_pos_order_paid()
        refund_order._generate_pos_order_invoice()
        return refund_order

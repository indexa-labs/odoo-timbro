"""Community Odoo tests for durable Checkout refund state transitions."""

from decimal import Decimal

from odoo.exceptions import ValidationError
from odoo.tests.common import tagged

from .test_pos_timbro import PosTimbroTests


@tagged("post_install", "-at_install")
class PosTimbroRefundTests(PosTimbroTests):
    def _captured_attempt(self, amount="118.00"):
        order, _line = self._draft_checkout_order()
        attempt = self.env["pos_timbro.checkout_attempt"].create({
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
            "amount": Decimal(amount),
            "idempotency_key": "checkout-refund-test-key",
            "locked": False,
        })
        self.env["pos_timbro.checkout_allocation"].sudo().create({
            "attempt_id": attempt.id,
            "allocation_id": "allocation_refund_test",
            "amount": Decimal(amount),
            "payment_method_summary": {"type": "card", "brand": "visa"},
        })
        return attempt

    def test_full_and_partial_reservations_are_durable_and_exhaust_remaining_balance(self):
        attempt = self._captured_attempt()
        refunds = self.env["pos_timbro.checkout_refund"]
        partial = refunds._create_for_attempt(attempt, Decimal("18.00"))
        self.assertEqual(partial.kind, "partial")
        self.assertEqual(partial.request_json["amount"]["minorUnits"], 1800)
        self.assertEqual(partial.payment_refund_status, "not_attempted")
        full = refunds._create_for_attempt(attempt, Decimal("100.00"))
        self.assertEqual(full.kind, "full")
        self.assertNotEqual(partial.idempotency_key, full.idempotency_key)
        with self.assertRaises(ValidationError):
            refunds._create_for_attempt(attempt, Decimal("0.01"))

    def test_provider_success_keeps_fiscal_coordination_pending(self):
        attempt = self._captured_attempt()
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, Decimal("18.00"))
        refund._refresh_from_refund({
            "id": "refund_0123456789abcdefghjkmnpq",
            "status": "succeeded",
            "providerOutcome": {"status": "succeeded", "reference": "provider-1"},
            "fiscalCoordination": {"status": "not_requested"},
        })
        self.assertEqual(refund.payment_refund_status, "succeeded")
        self.assertEqual(refund.fiscal_status, "not_requested")
        self.assertEqual(refund.state, "payment_succeeded")
        self.assertFalse(refund.fiscal_document_id)

    def test_unknown_provider_outcome_is_actionable_and_keeps_same_refund_identity(self):
        attempt = self._captured_attempt()
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, Decimal("18.00"))
        refund._refresh_from_refund({
            "id": "refund_0123456789abcdefghjkmnpq",
            "status": "unknown",
            "providerOutcome": {"status": "unknown", "message": "Outcome requires inquiry"},
            "fiscalCoordination": {"status": "not_requested"},
        })
        self.assertEqual(refund.state, "payment_unknown")
        self.assertTrue(refund._safe_projection()["canRetry"])
        self.assertIn("consulte", refund._safe_projection()["action"].lower())
        self.assertEqual(refund.source_version, refund.request_json["source"]["version"])

    def test_provider_success_creates_one_draft_e34_move_until_original_fiscal_acceptance(self):
        session = self._open_session()
        self.pos_session = session
        self.currency = session.currency_id
        self.pricelist = self.config.pricelist_id
        order_data = self._ui_order_data("timbro-refund-paid-0001")
        result = self.env["pos.order"].sync_from_ui([order_data])
        order = self.env["pos.order"].browse(result["pos.order"][0]["id"])
        attempt = self.env["pos_timbro.checkout_attempt"].create({
            "order_id": order.id,
            "environment": "test",
            "state": "succeeded",
            "payment_status": "succeeded",
            "payment_id": "payment_0123456789abcdefghjkmnpqr",
            "source_id": "odoo:company:1:pos.order:refund-paid",
            "source_version": "checkout-refund-paid",
            "source_hash": "b" * 64,
            "request_json": {"sale": {"reference": "ORDER-REFUND-PAID"}},
            "sale_json": {"reference": "ORDER-REFUND-PAID"},
            "amount": order.amount_total,
            "idempotency_key": "checkout-refund-paid-key",
            "locked": False,
        })
        self.env["pos_timbro.checkout_allocation"].sudo().create({
            "attempt_id": attempt.id,
            "allocation_id": "allocation_refund_paid",
            "amount": order.amount_total,
        })
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, order.amount_total)
        refund._refresh_from_refund({
            "id": "refund_0123456789abcdefghjkmnpr",
            "status": "succeeded",
            "providerOutcome": {"status": "succeeded"},
            "fiscalCoordination": {"status": "not_requested"},
        })
        move = refund._ensure_refund_move()
        self.assertEqual(move.move_type, "out_refund")
        self.assertEqual(move.state, "draft")
        self.assertEqual(move.l10n_latam_document_type_id.code, "34")
        self.assertEqual(move.reversed_entry_id, order.account_move)
        self.assertEqual(refund.refund_move_id, move)
        self.assertEqual(refund.fiscal_status, "pending")

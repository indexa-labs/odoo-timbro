"""Community Odoo tests for native POS refunds and durable Checkout recovery."""

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import tagged

from .test_pos_timbro import PosTimbroTests


@tagged("post_install", "-at_install")
class PosTimbroRefundTests(PosTimbroTests):
    def _accepted_original(self):
        session = self._open_session()
        self.pos_session = session
        self.currency = session.currency_id
        self.pricelist = self.config.pricelist_id
        order_data = self._ui_order_data("timbro-refund-original-0001")
        customer = self.env["res.partner"].create({
            "name": "Refund customer",
            "vat": "131793916",
            "company_id": self.company.id,
        })
        order_data.update({"partner_id": customer.id, "timbro_document_code": "31"})
        result = self.env["pos.order"].sync_from_ui([order_data])
        order = self.env["pos.order"].browse(result["pos.order"][0]["id"])
        move = order.account_move
        move.sudo().with_context(l10n_do_timbro_internal_projection=True).write({
            "timbro_operation_id": "123e4567-e89b-12d3-a456-426614174000",
            "timbro_operation_status": "accepted",
            "timbro_source_id": "source_original_refund_test",
            "timbro_source_version": "v1",
        })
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
            "amount": order.amount_total,
            "idempotency_key": "checkout-refund-test-key",
            "locked": False,
        })
        self.env["pos_timbro.checkout_allocation"].sudo().create({
            "attempt_id": attempt.id,
            "allocation_id": "allocation_refund_test",
            "amount": order.amount_total,
            "payment_method_summary": {"type": "card", "brand": "visa"},
        })
        return order, attempt

    def _native_refund(self, original, *, partial=False):
        refund_order = original._refund()
        if partial:
            line = refund_order.lines.filtered("refunded_orderline_id")[:1]
            line.with_context(timbro_checkout_internal=True).write({"qty": line.qty / 2})
            refund_order._compute_prices()
        payment_method = self.config.payment_method_ids.filtered("is_cash_count")[:1]
        self.env["pos.payment"].with_context(timbro_checkout_internal=True).create({
            "name": "Native refund",
            "pos_order_id": refund_order.id,
            "amount": refund_order.amount_total,
            "payment_method_id": payment_method.id,
            "payment_date": refund_order.date_order,
        })
        refund_order.amount_paid = refund_order._compute_amount_paid()
        refund_order.action_pos_order_paid()
        refund_order._generate_pos_order_invoice()
        return refund_order

    def test_full_and_partial_refunds_use_native_lines_and_exhaust_balance(self):
        original, attempt = self._accepted_original()
        partial_order = self._native_refund(original, partial=True)
        refunds = self.env["pos_timbro.checkout_refund"]
        partial = refunds._create_for_attempt(attempt, partial_order)
        self.assertEqual(partial.kind, "partial")
        self.assertEqual(partial.refund_order_id, partial_order)
        self.assertEqual(partial.refund_move_id, partial_order.account_move)
        self.assertEqual(partial.request_json["amount"]["minorUnits"], int(abs(partial_order.amount_total) * 100))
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

    def test_original_not_issued_blocks_reservation(self):
        original, attempt = self._accepted_original()
        original.account_move.sudo().with_context(l10n_do_timbro_internal_projection=True).write({
            "timbro_operation_status": "queued",
        })
        refund_order = original._refund()
        with self.assertRaises(UserError):
            self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)

    def test_provider_success_is_payment_succeeded_until_native_e34_is_accepted(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        refund._refresh_from_refund({
            "id": "refund_0123456789abcdefghjkmnpq",
            "status": "succeeded",
            "providerOutcome": {"status": "succeeded", "reference": "provider-1"},
            "fiscalCoordination": {"status": "pending"},
        })
        self.assertEqual(refund.payment_refund_status, "succeeded")
        self.assertEqual(refund.state, "payment_succeeded")
        self.assertNotEqual(refund.payment_refund_status, refund.fiscal_status)

    def test_provider_and_fiscal_acceptance_are_both_required_for_completed(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        refund._refresh_from_refund({
            "id": "refund_0123456789abcdefghjkmnpq",
            "status": "succeeded",
            "providerOutcome": {"status": "succeeded"},
            "fiscalCoordination": {
                "status": "accepted",
                "fiscalDocumentId": "fiscal_document_0123456789abcdefghjkmnpq",
                "reference": "E3400000001",
            },
        })
        self.assertEqual(refund.payment_refund_status, "succeeded")
        self.assertEqual(refund.fiscal_status, "accepted")
        self.assertEqual(refund.state, "completed")

    def test_duplicate_recovery_preserves_native_refund_identity(self):
        original, attempt = self._accepted_original()
        refund_order = self._native_refund(original, partial=True)
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        self.assertEqual(refund.refund_order_id, refund_order)
        self.assertEqual(refund.request_json["source"], {
            "id": refund.source_id,
            "version": refund.source_version,
        })
        self.assertTrue(refund.idempotency_key)
        duplicate = self.env["pos_timbro.checkout_refund"]._create_for_attempt(attempt, refund_order)
        self.assertEqual(duplicate, refund)

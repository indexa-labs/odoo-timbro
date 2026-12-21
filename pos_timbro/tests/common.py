"""Timbro Checkout's Payments API for tests of the register."""

import json
import re
from contextlib import contextmanager

import httpx
from odoo.addons.timbro.tests.common import FakeAuthorizationServer, routed_to

DECLINED_ATTEMPT = "declined_attempt"


def payment_fixture(status="requires_customer_action", *, declined=False, **overrides):
    """Build a Stage 3 `/v1` Payment fixture."""
    amount = overrides.get("amount") or {"currency": "DOP", "value": "118.00"}
    payment = {
        "id": overrides.get("id", "payment_00000000000000000000000001"),
        "object": "payment",
        "reference": overrides.get("reference", "ref-1"),
        "status": status,
        "capture": "automatic",
        "captureBefore": None,
        "hold": None,
        "split": None,
        "refundable": None,
        "amount": amount,
        "totalAmount": overrides.get("totalAmount", amount),
        "voluntaryTip": {"currency": amount["currency"], "value": "0.00"},
        "nextAction": (
            {
                "kind": "redirect_to_url",
                "url": "https://checkout.test.invalid/session",
                "expiresAt": "2026-12-20T20:20:00Z",
            }
            if status == "requires_customer_action"
            else None
        ),
        "lastDecline": {
            "code": "insufficient_funds",
            "message": "The card has insufficient funds.",
            "attemptedAt": "2026-12-20T20:15:00Z",
        }
        if declined
        else None,
    }
    if status == "succeeded":
        payment["capturedPayment"] = {"allocations": [{"id": "alloc_00000000000000000000000001", "amount": amount}]}
    payment.update(overrides)
    return payment


def refund_fixture(status="processing", **overrides):
    """Build a Stage 3 `/v1` Refund fixture."""
    amount = overrides.get("amount") or {"currency": "DOP", "value": "118.00"}
    refund = {
        "id": overrides.get("id", "refund_00000000000000000000000001"),
        "object": "refund",
        "paymentId": overrides.get("paymentId", "payment_00000000000000000000000001"),
        "refundReference": overrides.get("refundReference", "refund-ref-1"),
        "status": status,
        "amount": amount,
        "taxAmount": overrides.get("taxAmount"),
        "decline": {"code": "declined", "message": "Declined."} if status == "declined" else None,
    }
    refund.update(overrides)
    return refund


class FakeCheckout(FakeAuthorizationServer):
    """Timbro Checkout's Payments API behind `httpx.MockTransport`, so tests run the real Payments SDK.

    A created payment waits for the payer, then has a card declined, then succeeds: one step per read. A step is
    a Payment status, or `DECLINED_ATTEMPT` for a Payment that went back to `requires_customer_action` with a
    `lastDecline`. A created refund is processing, then takes `refund_statuses`, one per read; creating it again
    with the same `refundReference` returns it.
    """

    def __init__(
        self,
        statuses=("requires_customer_action", DECLINED_ATTEMPT, "succeeded"),
        refund_statuses=("processing", "succeeded"),
    ):
        super().__init__()
        self.statuses = statuses
        self.refund_statuses = refund_statuses
        self.payments = {}
        self.reads = {}
        self.canceled = set()
        self.refunds = {}
        self.refund_reads = {}

    def __call__(self, request):
        answer = self.authorize(request) or self.authorized(request)
        if answer is not None:
            return answer
        path, method = request.url.path, request.method
        if method == "POST" and path == "/v1/payments":
            body = json.loads(request.content)
            if body.get("expiresAfterSeconds") != 600:
                return httpx.Response(400, json={"code": "invalid_request", "title": "Ten minute expiry required"})
            sale = body.get("sale") or {}
            if sale.get("kind") != "amount" or "tax" not in sale:
                return httpx.Response(400, json={"code": "payment_tax_required", "title": "Tax required"})
            payment_id = f"payment_{len(self.payments) + 1:026d}"
            self.payments[payment_id] = body
            return httpx.Response(201, json=self._payment(payment_id, "requires_customer_action"))
        match = re.fullmatch(r"/v1/payments/([^/]+)", path)
        if method == "GET" and match and match[1] in self.payments:
            self.reads[match[1]] = self.reads.get(match[1], 0) + 1
            if match[1] in self.canceled:
                return httpx.Response(200, json=self._payment(match[1], "canceled"))
            status = self.statuses[min(self.reads[match[1]], len(self.statuses)) - 1]
            return httpx.Response(200, json=self._payment(match[1], status))
        match = re.fullmatch(r"/v1/payments/([^/]+)/cancel", path)
        if method == "POST" and match and match[1] in self.payments:
            self.canceled.add(match[1])
            return httpx.Response(200, json=self._payment(match[1], "canceled"))
        if method == "POST" and path == "/v1/refunds":
            body = json.loads(request.content)
            for refund_id, created in self.refunds.items():
                if created["refundReference"] == body["refundReference"]:
                    return httpx.Response(200, json=self._refund(refund_id))
            refund_id = f"refund_{len(self.refunds) + 1:026d}"
            self.refunds[refund_id] = body
            return httpx.Response(201, json=self._refund(refund_id))
        match = re.fullmatch(r"/v1/refunds/([^/]+)", path)
        if method == "GET" and match and match[1] in self.refunds:
            self.refund_reads[match[1]] = self.refund_reads.get(match[1], 0) + 1
            return httpx.Response(200, json=self._refund(match[1]))
        raise AssertionError(f"unexpected Checkout call {method} {path}")

    def _refund(self, refund_id):
        body = self.refunds[refund_id]
        reads = self.refund_reads.get(refund_id, 0)
        status = self.refund_statuses[min(reads, len(self.refund_statuses)) - 1] if reads else "processing"
        return refund_fixture(
            status,
            id=refund_id,
            paymentId=body["paymentId"],
            refundReference=body["refundReference"],
            amount=body["amount"],
            taxAmount=body.get("taxAmount"),
        )

    def _payment(self, payment_id, status):
        body = self.payments[payment_id]
        amount = body["sale"]["amount"]
        declined = status == DECLINED_ATTEMPT
        payment = payment_fixture(
            "requires_customer_action" if declined else status,
            declined=declined,
            id=payment_id,
            reference=body["reference"],
            amount=amount,
            totalAmount=amount,
        )
        return payment


@contextmanager
def fake_checkout(**options):
    """Route every Timbro SDK call in the block to a new `FakeCheckout`."""
    with routed_to(FakeCheckout(**options)) as checkout:
        yield checkout

"""Timbro Checkout's Payments API for tests of the register."""

import json
import re
from contextlib import contextmanager
from unittest.mock import patch

import httpx
from odoo.addons.payment_timbro.models.res_company import payments_client
from odoo.addons.timbro.tests.common import FakeAuthorizationServer
from timbro_payments import testing

DECLINED_ATTEMPT = "declined_attempt"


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
            if "tax" not in body:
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
        return testing.refund(
            status,
            id=refund_id,
            paymentId=body["paymentId"],
            refundReference=body["refundReference"],
            amount=body["amount"],
        )

    def _payment(self, payment_id, status):
        body = self.payments[payment_id]
        declined = status == DECLINED_ATTEMPT
        payment = testing.payment(
            "requires_customer_action" if declined else status,
            declined=declined,
            id=payment_id,
            paymentReference=body["paymentReference"],
            amount=body["amount"],
            totalAmount=body["amount"],
        )
        if status == "succeeded":
            payment["capturedPayment"]["allocations"][0]["amount"] = body["amount"]
        return payment


@contextmanager
def fake_checkout(**options):
    """Route every Timbro Payments call in the block to a new `FakeCheckout`."""
    checkout = FakeCheckout(**options)
    transport = httpx.Client(transport=httpx.MockTransport(checkout))

    def client(credential, base_url, **_kwargs):
        return payments_client(credential, base_url, http_client=transport)

    with patch("odoo.addons.payment_timbro.models.res_company.payments_client", side_effect=client):
        yield checkout

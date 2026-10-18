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
    `lastDecline`.
    """

    def __init__(self, statuses=("requires_customer_action", DECLINED_ATTEMPT, "succeeded")):
        super().__init__()
        self.statuses = statuses
        self.payments = {}
        self.reads = {}
        self.canceled = set()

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
        raise AssertionError(f"unexpected Checkout call {method} {path}")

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

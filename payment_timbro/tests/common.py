import json
import re
from contextlib import contextmanager
from unittest.mock import patch

import httpx
from timbro_payments import testing

from ..models.res_company import payments_client


class FakeCheckout:
    """Timbro Checkout's payments and refunds behind `httpx.MockTransport`, so tests run the real Payments SDK.

    Every read answers with `payment_status` or `refund_status`; set them to move the payer or Timbro along.
    """

    def __init__(self):
        self.payments = {}
        self.refunds = {}
        self.payment_status = "requires_customer_action"
        self.refund_status = "operator_required"

    def __call__(self, request):
        path, method = request.url.path, request.method
        if method == "POST" and path == "/v1/payments":
            payment_id = f"payment_{len(self.payments) + 1:026d}"
            self.payments[payment_id] = json.loads(request.content)
            return httpx.Response(201, json=self._payment(payment_id))
        if method == "POST" and path == "/v1/refunds":
            refund_id = f"refund_{len(self.refunds) + 1:027d}"
            self.refunds[refund_id] = json.loads(request.content)
            return httpx.Response(201, json=self._refund(refund_id))
        match = re.fullmatch(r"/v1/(payments|refunds)/([^/]+)", path)
        if method == "GET" and match:
            build = self._payment if match[1] == "payments" else self._refund
            return httpx.Response(200, json=build(match[2]))
        raise AssertionError(f"unexpected Checkout call {method} {path}")

    def _payment(self, payment_id):
        body = self.payments[payment_id]
        payment = testing.payment(
            self.payment_status,
            id=payment_id,
            paymentReference=body["paymentReference"],
            amount=body["amount"],
            totalAmount=body["amount"],
        )
        if self.payment_status == "succeeded":
            payment["capturedPayment"]["allocations"][0]["amount"] = body["amount"]
        return payment

    def _refund(self, refund_id):
        body = self.refunds[refund_id]
        return testing.refund(
            self.refund_status,
            id=refund_id,
            paymentId=body["paymentId"],
            refundReference=body["refundReference"],
            amount=body["amount"],
        )


@contextmanager
def fake_checkout():
    """Route every Timbro Payments call in the block to a new `FakeCheckout`."""
    checkout = FakeCheckout()
    transport = httpx.Client(transport=httpx.MockTransport(checkout))

    def client(key, origin, **_kwargs):
        return payments_client(key, origin, http_client=transport)

    with patch("odoo.addons.payment_timbro.models.res_company.payments_client", side_effect=client):
        yield checkout

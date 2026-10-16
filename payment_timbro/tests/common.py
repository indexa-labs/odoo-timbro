import json
import re
from contextlib import contextmanager
from unittest.mock import patch

import httpx
from odoo.addons.timbro.tests.common import FakeAuthorizationServer
from timbro_payments import testing

from ..models.res_company import payments_client


class FakeCheckout(FakeAuthorizationServer):
    """Timbro Checkout's payments and refunds behind `httpx.MockTransport`, so tests run the real Payments SDK.

    Every read answers with `payment_status` or `refund_status`; set them to move the payer or Timbro along.
    A payment that collects an invoice by id takes its amount from `invoice_totals`, as Checkout reads it
    from the accepted e-CF.
    """

    def __init__(self):
        super().__init__()
        self.payments = {}
        self.refunds = {}
        self.invoice_totals = {}
        self.canceled = set()
        self.refund_invoices = {}
        self.payment_status = "requires_customer_action"
        self.refund_status = "operator_required"

    def __call__(self, request):
        answer = self.authorize(request) or self.authorized(request)
        if answer is not None:
            return answer
        path, method = request.url.path, request.method
        if method == "POST" and path == "/v1/payments":
            payment_id = f"payment_{len(self.payments) + 1:026d}"
            body = json.loads(request.content)
            if "invoicing" in body:
                body["amount"] = self.invoice_totals[body["invoicing"]["invoiceId"]]
            self.payments[payment_id] = body
            return httpx.Response(201, json=self._payment(payment_id))
        match = re.fullmatch(r"/v1/payments/([^/]+)/cancel", path)
        if method == "POST" and match:
            self.canceled.add(match[1])
            return httpx.Response(200, json=self._payment(match[1]))
        match = re.fullmatch(r"/v1/refunds/([^/]+)/invoice", path)
        if method == "PUT" and match:
            self.refund_invoices[match[1]] = json.loads(request.content)["invoiceId"]
            return httpx.Response(200, json=self._refund(match[1]))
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
        status = "canceled" if payment_id in self.canceled else self.payment_status
        payment = testing.payment(
            status,
            id=payment_id,
            paymentReference=body["paymentReference"],
            amount=body["amount"],
            totalAmount=body["amount"],
            invoiceId=body.get("invoicing", {}).get("invoiceId"),
        )
        if status == "succeeded":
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
            invoiceId=self.refund_invoices.get(refund_id),
        )


@contextmanager
def fake_checkout():
    """Route every Timbro Payments call in the block to a new `FakeCheckout`."""
    checkout = FakeCheckout()
    transport = httpx.Client(transport=httpx.MockTransport(checkout))

    def client(credential, origin, **_kwargs):
        return payments_client(credential, origin, http_client=transport)

    with patch("odoo.addons.payment_timbro.models.res_company.payments_client", side_effect=client):
        yield checkout

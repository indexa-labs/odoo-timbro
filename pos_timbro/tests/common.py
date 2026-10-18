"""Shared setup for Timbro POS browser tours."""

import json
import re
from contextlib import contextmanager
from unittest.mock import patch

import httpx
from lxml import html
from odoo.addons.l10n_do_timbro.tests.common import connect_timbro
from odoo.addons.payment_timbro.models.res_company import payments_client
from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon
from odoo.addons.timbro.tests.common import FakeAuthorizationServer
from timbro_payments import testing


def fiscal_header(receipt):
    """Each line of a ticket's fiscal header, as printed."""
    lines = html.fromstring(receipt).xpath("//div[@name='timbro_fiscal_header']/div")
    return [" ".join(line.text_content().split()) for line in lines]


class TimbroPosTourCommon(TestPointOfSaleHttpCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.main_pos_config.company_id
        company.country_id = cls.env.ref("base.do")
        company.account_fiscal_country_id = cls.env.ref("base.do")
        dop = cls.env.ref("base.DOP")
        dop.active = True
        company.currency_id = dop
        tax_group = cls.env["account.tax.group"].create(
            {
                "name": "POS Timbro ITBIS",
                "company_id": company.id,
                "country_id": company.country_id.id,
            }
        )
        tax = cls.env["account.tax"].create(
            {
                "name": "POS Timbro ITBIS 18",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": company.id,
                "tax_group_id": tax_group.id,
                "l10n_do_tax_classification": "itbis_18",
            }
        )
        cls.anonymous = cls.env["res.partner"].create(
            {
                "name": "Consumidor POS sin RNC",
                "company_id": company.id,
            }
        )
        company.l10n_do_final_consumer_partner_id = cls.anonymous
        cls.rnc_customer = cls.env["res.partner"].create(
            {
                "name": "Cliente Crédito Fiscal",
                "vat": "101850043",
                "country_id": company.country_id.id,
            }
        )
        # Without a country Odoo does not check the tax ID, so a mistyped RNC can be saved from the register.
        cls.mistyped_rnc_customer = cls.env["res.partner"].create({"name": "Cliente RNC errado", "vat": "101850044"})
        pricelist = cls.env["product.pricelist"].create(
            {
                "name": "Timbro POS DOP",
                "currency_id": dop.id,
            }
        )
        cls.main_pos_config.write(
            {
                "pricelist_id": pricelist.id,
                "available_pricelist_ids": [(6, 0, pricelist.ids)],
            }
        )
        cls.env["product.product"].create(
            [
                {
                    "name": "Timbro POS good",
                    "available_in_pos": True,
                    "list_price": 100,
                    "company_id": company.id,
                    "taxes_id": [(6, 0, tax.ids)],
                },
                {
                    "name": "Timbro POS premium",
                    "available_in_pos": True,
                    "list_price": 211864.41,
                    "company_id": company.id,
                    "taxes_id": [(6, 0, tax.ids)],
                },
            ]
        )
        company.sudo().write(
            {
                "vat": "131793916",
                "phone": "809-555-0100",
                "email": "pos@example.com",
                "website": "https://pos.example",
            }
        )
        connect_timbro(company)
        cls.timbro_pricelist = pricelist
        cls.timbro_tax = tax

    @classmethod
    def _create_timbro_config(cls, name, code, **values):
        cash_journal = cls.env["account.journal"].create(
            {
                "name": f"{name} Cash",
                "type": "cash",
                "company_id": cls.main_pos_config.company_id.id,
                "code": code,
            }
        )
        cash_method = cls.env["pos.payment.method"].create(
            {
                "name": f"{name} Cash",
                "journal_id": cash_journal.id,
                "type": "cash",
            }
        )
        return cls.env["pos.config"].create(
            {
                "name": name,
                "company_id": cls.main_pos_config.company_id.id,
                "payment_method_ids": [(6, 0, cash_method.ids)],
                "use_pricelist": True,
                "available_pricelist_ids": [(6, 0, cls.timbro_pricelist.ids)],
                "pricelist_id": cls.timbro_pricelist.id,
                "l10n_do_pos_fiscal_family": "e",
                **values,
            }
        )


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

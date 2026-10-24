"""A self-order kiosk that collects with a Timbro Checkout QR, and the public routes it calls."""

import json
import uuid
from contextlib import contextmanager
from unittest.mock import patch

import httpx
from odoo import Command
from odoo.addons.payment_timbro.models.res_company import payments_client
from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon
from odoo.addons.pos_timbro.tests.common import FakeCheckout
from odoo.addons.timbro.tests.common import connect_timbro


class PaidCheckout(FakeCheckout):
    """Checkout once the customer paid: a payment stays succeeded when the kiosk cancels it."""

    def __call__(self, request):
        answer = self.authorize(request) or self.authorized(request)
        if answer is not None:
            return answer
        if request.method == "POST" and request.url.path.endswith("/cancel"):
            return httpx.Response(200, json=self._payment(request.url.path.split("/")[-2], "succeeded"))
        return super().__call__(request)


@contextmanager
def paid_checkout():
    checkout = PaidCheckout(statuses=("succeeded",))
    transport = httpx.Client(transport=httpx.MockTransport(checkout))

    def client(credential, base_url, **_kwargs):
        return payments_client(credential, base_url, http_client=transport)

    with patch("odoo.addons.payment_timbro.models.res_company.payments_client", side_effect=client):
        yield checkout


class TimbroKioskCommon(TestPointOfSaleHttpCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.main_pos_config.company_id
        dop = cls.env.ref("base.DOP")
        dop.active = True
        company.currency_id = dop
        country = company.account_fiscal_country_id
        tax_group = cls.env["account.tax.group"].create(
            {"name": "Kiosk Checkout ITBIS", "company_id": company.id, "country_id": country.id}
        )
        tax = cls.env["account.tax"].create(
            {
                "name": "Kiosk Checkout ITBIS 18",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": company.id,
                "country_id": country.id,
                "tax_group_id": tax_group.id,
            }
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Kiosk good",
                "available_in_pos": True,
                "list_price": 100,
                "company_id": company.id,
                "taxes_id": [Command.set(tax.ids)],
                "pos_categ_ids": [Command.set(cls.env["pos.category"].create({"name": "Kiosk test"}).ids)],
            }
        )
        connect_timbro(company)
        pricelist = cls.env["product.pricelist"].create({"name": "Kiosk Checkout DOP", "currency_id": dop.id})
        cls.checkout_method = cls.env["pos.payment.method"].create(
            {
                "name": "Timbro Checkout",
                "type": "bank",
                "payment_method_type": "external_qr",
                "payment_provider": "timbro",
                "journal_id": cls.bank_journal.id,
            }
        )
        cls.kiosk = cls.env["pos.config"].create(
            {
                "name": "Quiosco Checkout",
                "company_id": company.id,
                "payment_method_ids": [Command.set(cls.checkout_method.ids)],
                "use_pricelist": True,
                "available_pricelist_ids": [Command.set(pricelist.ids)],
                "pricelist_id": pricelist.id,
                "self_ordering_mode": "kiosk",
                "self_ordering_pay_after": "each",
                "self_ordering_service_mode": "counter",
                "self_ordering_default_user_id": cls.pos_user.id,
                "use_presets": False,
            }
        )
        cls.kiosk.with_user(cls.pos_user).open_ui()
        cls.kiosk.current_session_id.set_opening_control(0, "")

    def kiosk_call(self, route, **params):
        """Call one of the kiosk's public routes as its browser does; return the JSON-RPC response."""
        response = self.url_open(
            route,
            json.dumps({"jsonrpc": "2.0", "params": {"access_token": self.kiosk.access_token, **params}}),
            headers={"Content-Type": "application/json"},
        )
        return response.json()

    def kiosk_order(self, price_unit=100, **values):
        """Order one good at the kiosk at `price_unit`, which the server reprices; return the draft order."""
        order = {
            "id": None,
            "uuid": str(uuid.uuid4()),
            "session_id": self.kiosk.current_session_id.id,
            "state": "draft",
            "preset_id": False,
            "amount_total": 0,
            "amount_paid": 0,
            "amount_tax": 0,
            "amount_return": 0,
            "lines": [
                [
                    Command.CREATE,
                    0,
                    {
                        "uuid": str(uuid.uuid4()),
                        "product_id": self.product.id,
                        "qty": 1,
                        "price_unit": price_unit,
                        "price_extra": 0,
                        "price_subtotal": 0,
                        "price_subtotal_incl": 0,
                        "tax_ids": self.product.taxes_id.ids,
                        "attribute_value_ids": [],
                    },
                ]
            ],
            "payment_ids": [],
            **values,
        }
        response = self.kiosk_call("/pos-self-order/process-order/kiosk", order=order, table_identifier=None)
        return self.env["pos.order"].browse(response["result"]["pos.order"][0]["id"])

    def qr_call(self, route, order, **params):
        return self.kiosk_call(
            f"/pos-self-order/timbro/{route}", order_id=order.id, order_access_token=order.access_token, **params
        )

import base64
import json
import re
from contextlib import contextmanager
from unittest.mock import patch

import httpx

API_KEY = "sk_test_odoo_native"
WEBHOOK_SECRET = "whsec_" + base64.b64encode(b"odoo-native-webhook-secret-0001").decode()
ISSUER_TAX_ID = "131793916"


def business(*, rnc=ISSUER_TAX_ID, invoices="active", payments="active", requirements=(), unready_types=(), live=None):
    """A Checkout business whose capabilities in test mode have the given statuses.

    Every e-CF type is ready to issue except `unready_types`, such as ("E31",). `live` maps each live
    e-CF type that cannot be issued to its reasons, such as {"E32": ["authorization_missing"]}; None leaves
    live invoicing inactive without saying why, and {} makes it active.
    """

    def capability(status):
        return {
            "requested": True,
            "test": {"status": status},
            "live": {"status": "active" if live == {} else "inactive"},
        }

    return {
        "object": "merchant_business",
        "id": "business_00000000000000000000000001",
        "rnc": rnc,
        "legalName": "Colmado Timbro",
        "revision": 1,
        "capabilities": {"invoices": capability(invoices), "payments": capability(payments)},
        "fiscalDetails": {},
        "paymentsProfile": None,
        "invoicing": {
            "test": {
                "status": "available",
                "documentTypes": [
                    {"type": code, "status": "actionRequired", "reasons": ["range_exhausted"], "numbering": None}
                    for code in unready_types
                ],
            },
            "live": {
                "status": "available",
                "documentTypes": [
                    {"type": code, "status": "actionRequired", "reasons": reasons, "numbering": None}
                    for code, reasons in (live or {}).items()
                ],
                "sequences": [],
            },
        },
        "requirements": list(requirements),
        "onboardingUrl": "https://app.timbro.do/onboarding",
    }


def connect_timbro(company, *, key=API_KEY, **values):
    """Store an API key and a ready test-mode integration without calling Timbro."""
    env = company.env
    values = {
        "api_key": key,
        "mode": "test",
        "database_uuid": env["ir.config_parameter"].sudo().get_str("database.uuid"),
        "state": "connected",
        "invoices_status": "active",
        "payments_status": "active",
        **values,
    }
    integration = company._timbro_integration()
    if integration:
        integration.write(values)
    else:
        env["timbro.integration"].sudo().create({"company_id": company.id, **values})


class FakeTimbro:
    """The business and webhook endpoints of the Timbro API behind `httpx.MockTransport`, so tests run the real SDK.

    `business` is what `GET /v1/business` answers. Add-ons that call more of the API subclass it and answer
    their own routes before delegating here.
    """

    def __init__(self):
        self.business = business()
        self.webhook_endpoints = {}

    def __call__(self, request):
        path, method = request.url.path, request.method
        if method == "GET" and path == "/v1/business":
            return httpx.Response(200, json=self.business)
        if method == "POST" and path == "/v1/webhook-endpoints":
            endpoint = {
                "id": f"we_{len(self.webhook_endpoints) + 1:026d}",
                "object": "webhook_endpoint",
                **json.loads(request.content),
                "status": "active",
                "secretCreatedAt": "2026-10-01T12:00:00Z",
                "previousSecretExpiresAt": None,
                "createdAt": "2026-10-01T12:00:00Z",
                "secret": WEBHOOK_SECRET,
            }
            self.webhook_endpoints[endpoint["id"]] = endpoint
            return httpx.Response(201, json=endpoint)
        match = re.fullmatch(r"/v1/webhook-endpoints/([^/]+)", path)
        if method == "DELETE" and match and self.webhook_endpoints.pop(match[1], None):
            return httpx.Response(204)
        raise AssertionError(f"unexpected Timbro call {method} {path}")


def refusal(status, code="invalid_request"):
    """A Timbro Problem response that refuses a whole request."""
    return httpx.Response(
        status,
        json={
            "code": code,
            "title": "Refused",
            "problems": [{"path": "/x", "code": "invalid", "message": "x"}],
        },
    )


@contextmanager
def routed_to(timbro):
    """Route every call the Timbro SDK makes in the block to `timbro`."""
    client = httpx.Client(transport=httpx.MockTransport(timbro))
    with patch("odoo.addons.timbro.models.client.shared_http_client", return_value=client):
        yield timbro


@contextmanager
def fake_timbro():
    """Route every Timbro SDK call in the block to a new `FakeTimbro`."""
    with routed_to(FakeTimbro()) as timbro:
        yield timbro


def timbro_company(env, name="Colmado Timbro", vat=ISSUER_TAX_ID, country_code="DO"):
    """Create a company with an RNC and peso currency, and return its env and the company.

    A company in the Dominican Republic gets the country's fiscal behavior from the installed localization
    add-ons; pass `country_code=False` for one that stays out of it.
    """
    env.ref("base.DOP").active = True
    company = env["res.company"].create(
        {
            "name": name,
            "country_id": env.ref(f"base.{country_code.lower()}").id if country_code else False,
            "currency_id": env.ref("base.DOP").id,
            "vat": vat,
        }
    )
    env.user.company_ids |= company
    env = env(context=dict(env.context, allowed_company_ids=company.ids))
    return env, company.with_env(env)

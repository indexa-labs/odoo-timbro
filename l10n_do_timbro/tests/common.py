import base64
import hashlib
import json
import re
from contextlib import contextmanager
from unittest.mock import patch

import httpx
from timbro_invoices import testing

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
    """Store an API key and a ready test-mode connection without calling Timbro."""
    env = company.env
    company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
        {
            "timbro_api_key": key,
            "timbro_mode": "test",
            "timbro_database_uuid": env["ir.config_parameter"].sudo().get_str("database.uuid"),
            "timbro_connection_state": "connected",
            "timbro_invoices_status": "active",
            "timbro_payments_status": "active",
            **values,
        }
    )


XML = b"<ECF/>"
PDF = b"%PDF-1.7\n"
FILE_HEADERS = {"timbro-file-created-at": "2026-10-01T12:00:00.000Z", "timbro-certificate-sha256": "c" * 64}


def problem(status, code, path="/x"):
    """A Timbro Problem response refusing one request field."""
    return httpx.Response(
        status,
        json={
            "code": code,
            "title": "Invalid request",
            "problems": [{"path": path, "code": "invalid", "message": "x"}],
        },
    )


class FakeTimbro:
    """The Timbro API behind `httpx.MockTransport`, so tests run the real Invoices SDK.

    `business` is what `GET /v1/business` answers. Every invoice it receives is accepted with a
    sequential e-NCF and ready XML and PDF. Set `refusal` to an `httpx.Response` to answer invoice
    creation with it instead, or `invoice_overrides` to change the invoices it creates, such as their status.
    """

    def __init__(self):
        self.business = business()
        self.webhook_endpoints = {}
        self.deliveries = {}
        self.delivery_state = "submitted"
        self.invoices = {}
        self.created = []
        self.refusal = None
        self.invoice_overrides = {}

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
        if method == "POST" and path == "/v1/invoices":
            return self.refusal or self._accept(json.loads(request.content))
        if method == "GET" and path == "/v1/invoices":
            reference = request.url.params.get("invoiceReference")
            found = [invoice for invoice in self.invoices.values() if invoice["invoiceReference"] == reference]
            return httpx.Response(200, json={"object": "list", "data": found, "hasMore": False, "nextCursor": None})
        match = re.fullmatch(r"/v1/invoices/([^/]+)/deliveries(?:/([^/]+))?", path)
        if match and match[1] in self.invoices:
            if method == "POST":
                delivery_id = f"delivery_{len(self.deliveries) + 1:025d}"
                self.deliveries[delivery_id] = {"invoiceId": match[1], **json.loads(request.content)}
                return httpx.Response(201, json=self._delivery(delivery_id))
            if method == "GET" and match[2] in self.deliveries:
                return httpx.Response(200, json=self._delivery(match[2]))
        match = re.fullmatch(r"/v1/invoices/([^/]+)(?:/files/(xml|pdf))?", path)
        if method == "GET" and match and match[1] in self.invoices:
            invoice = self.invoices[match[1]]
            if not match[2]:
                return httpx.Response(200, json=invoice)
            return self._file(invoice, match[2])
        raise AssertionError(f"unexpected Timbro call {method} {path}")

    def _accept(self, request):
        self.created.append(request)
        sequence = len(self.created)
        invoice_type = request["type"]
        # The SDK's own Invoice fixture keeps this fake on the published contract.
        invoice = testing.invoice(
            id=f"00000000-0000-4000-8000-{sequence:012d}",
            invoiceReference=request["invoiceReference"],
            type=invoice_type,
            issuerTaxId=ISSUER_TAX_ID,
            currency=request["currency"],
            buyer=request.get("buyer") or {"kind": "anonymous"},
            items=request["items"],
            paymentTerms=request["paymentTerms"],
            source={**request["source"], "contentSha256": "d" * 64},
            fiscalIdentity={
                "type": invoice_type,
                "eNcf": f"{invoice_type}{sequence:010d}",
                "signature": {
                    "signedAt": "2026-10-01T08:00:00-04:00",
                    "securityCode": "Ab3+9z",
                    "verificationUrl": f"https://ecf.dgii.gov.do/testecf/ConsultaTimbre?ENCF={invoice_type}{sequence:010d}",
                },
            },
            files={
                "xml": {
                    "status": "ready",
                    "sha256": _sha256(XML),
                    "byteLength": len(XML),
                    "mediaType": "application/xml",
                    "createdAt": "2026-10-01T12:00:00Z",
                },
                "pdf": {
                    "status": "ready",
                    "pdfSha256": _sha256(PDF),
                    "byteLength": len(PDF),
                    "pageCount": 1,
                    "layout": "a4",
                    "mediaType": "application/pdf",
                    "createdAt": "2026-10-01T12:00:00Z",
                    "signedSourceSha256": _sha256(XML),
                },
            },
        )
        invoice.update(self.invoice_overrides)
        self.invoices[invoice["id"]] = invoice
        return httpx.Response(201, json=invoice)

    def _delivery(self, delivery_id):
        delivery = self.deliveries[delivery_id]
        return {
            "id": delivery_id,
            "invoiceId": delivery["invoiceId"],
            "recipientEmail": delivery["recipientEmail"],
            "attachments": {"pdf": True, "xml": True, **delivery.get("attachments", {})},
            "state": self.delivery_state,
            "link": f"https://timbro.do/e-cf/{delivery_id}",
            "lastResultCode": None,
            "providerDeliveryId": None,
            "createdAt": "2026-10-01T12:00:00Z",
            "updatedAt": "2026-10-01T12:00:00Z",
        }

    def _file(self, invoice, kind):
        content = XML if kind == "xml" else PDF
        headers = {**FILE_HEADERS, "timbro-file-sha256": _sha256(content), "timbro-invoice-id": invoice["id"]}
        if kind == "xml":
            headers["timbro-security-code"] = "A1B2C3"
        else:
            headers.update(
                {
                    "timbro-pdf-sha256": _sha256(content),
                    "timbro-encf": invoice["fiscalIdentity"]["eNcf"],
                    "timbro-invoice-type": invoice["type"],
                    "timbro-pdf-layout": "a4",
                    "timbro-page-count": "1",
                    "timbro-signed-source-sha256": _sha256(XML),
                }
            )
        media_type = "application/xml" if kind == "xml" else "application/pdf"
        return httpx.Response(200, content=content, headers={**headers, "content-type": media_type})


def _sha256(content):
    return hashlib.sha256(content).hexdigest()


@contextmanager
def fake_timbro():
    """Route every Timbro Invoices SDK call in the block to a new `FakeTimbro`."""
    timbro = FakeTimbro()
    client = httpx.Client(transport=httpx.MockTransport(timbro))
    with patch("odoo.addons.l10n_do_timbro.models.client.shared_http_client", return_value=client):
        yield timbro


def dominican_company(env, name="Colmado Timbro", vat=ISSUER_TAX_ID):
    """Create a Dominican company on the native DO chart and return its env, company, sales journal, and ITBIS."""
    env.ref("base.DOP").active = True
    company = env["res.company"].create(
        {
            "name": name,
            "country_id": env.ref("base.do").id,
            "currency_id": env.ref("base.DOP").id,
            "vat": vat,
        }
    )
    env.user.company_ids |= company
    env["account.chart.template"].try_loading("do", company, install_demo=False)
    env = env(context=dict(env.context, allowed_company_ids=company.ids))
    company = company.with_env(env)
    journal = env["account.journal"].search([("company_id", "=", company.id), ("type", "=", "sale")], limit=1)
    tax = env["account.chart.template"].with_company(company).ref("tax_18_sale")
    return env, company, journal, tax

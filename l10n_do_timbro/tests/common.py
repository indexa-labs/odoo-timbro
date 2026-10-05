import hashlib
import json
import re
from contextlib import contextmanager
from unittest.mock import patch

import httpx

from ..models.readiness_projection import DOCUMENT_TYPES

BILLING_KEY = "tmb_sandbox_MDEyMzQ1Njc4OWFiY2RlZg.MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY"
SOURCE_ID = "11111111-1111-4111-8111-111111111111"
ISSUER_ID = "22222222-2222-4222-8222-222222222222"
ISSUER_TAX_ID = "131793916"


def numbering_readiness(*, ready=("32",), issuer_tax_id=ISSUER_TAX_ID):
    documents = {}
    for document_type in DOCUMENT_TYPES:
        if document_type in ready:
            documents[f"e{document_type}"] = {
                "document_type": document_type,
                "status": "ready",
                "selected": {
                    "authorization_id": f"authorization-e{document_type}",
                    "state": "active",
                    "starts_at": "1",
                    "ends_at": "10000",
                    "verified_next_unused": {"kind": "sequence", "sequence": "17"},
                    "next_available_sequence": "17",
                    "remaining_capacity": 9984,
                    "expires_on": "31-12-2028",
                },
                "unavailable_reason": None,
            }
        else:
            documents[f"e{document_type}"] = {
                "document_type": document_type,
                "status": "action_required",
                "selected": None,
                "unavailable_reason": "authorization_missing",
            }
    return {
        "object": "fiscal_number_authorization_readiness",
        "source_connection_id": SOURCE_ID,
        "legal_issuer_id": ISSUER_ID,
        "issuer_tax_id": issuer_tax_id,
        "environment": "sandbox",
        "effective_on": "2026-09-11",
        "documents": documents,
    }


def custody_readiness(status="ready"):
    return {
        "organization_id": "33333333-3333-4333-8333-333333333333",
        "legal_issuer_id": ISSUER_ID,
        "environment": "sandbox",
        "status": status,
    }


def connect_timbro(company, *, key=BILLING_KEY, **values):
    """Store a billing key and a connected identity without calling Timbro."""
    env = company.env
    company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
        {
            "timbro_billing_key": key,
            "timbro_source_connection_id": SOURCE_ID,
            "timbro_environment": "sandbox",
            "timbro_database_uuid": env["ir.config_parameter"].sudo().get_str("database.uuid"),
            "timbro_connection_state": "connected",
            "timbro_issuer_tax_id": company._timbro_company_tax_id() or False,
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


class FakeStamp:
    """Timbro's Stamp API behind `httpx.MockTransport`, so tests run the real Invoices SDK.

    Every invoice it receives is accepted with a sequential e-NCF and ready XML and PDF.
    Set `refusal` to an `httpx.Response` to answer invoice creation with it instead.
    """

    def __init__(self):
        self.invoices = {}
        self.created = []
        self.refusal = None

    def __call__(self, request):
        path, method = request.url.path, request.method
        if method == "GET" and path == "/v1/fiscal-number-authorizations/readiness":
            return httpx.Response(200, json=numbering_readiness(ready=("31", "32")))
        if method == "GET" and path == "/v1/certificate-custody/readiness":
            return httpx.Response(200, json=custody_readiness())
        if method == "POST" and path == "/v1/invoices":
            return self.refusal or self._accept(json.loads(request.content))
        if method == "GET" and path == "/v1/invoices":
            reference = request.url.params.get("invoiceReference")
            found = [invoice for invoice in self.invoices.values() if invoice["invoiceReference"] == reference]
            return httpx.Response(200, json={"object": "list", "data": found, "hasMore": False, "nextCursor": None})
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
        invoice = {
            "id": f"00000000-0000-4000-8000-{sequence:012d}",
            "invoiceReference": request["invoiceReference"],
            "type": invoice_type,
            "status": "accepted",
            "environment": "sandbox",
            "issuerTaxId": ISSUER_TAX_ID,
            "currency": request["currency"],
            "buyer": request.get("buyer") or {"kind": "anonymous"},
            "items": request["items"],
            "paymentTerms": request["paymentTerms"],
            "source": {**request["source"], "contentSha256": "d" * 64},
            "fiscalIdentity": {"type": invoice_type, "eNcf": f"{invoice_type}{sequence:010d}"},
            "acceptedAt": "2026-10-01T12:00:00Z",
            "latestEvent": None,
            "diagnostics": [],
            "files": {
                "xml": {
                    "status": "ready",
                    "sha256": _sha256(XML),
                    "byteLength": len(XML),
                    "mediaType": "application/xml",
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
        }
        self.invoices[invoice["id"]] = invoice
        return httpx.Response(201, json=invoice)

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
def fake_stamp():
    """Route every Timbro call in the block to a new `FakeStamp`."""
    stamp = FakeStamp()
    client = httpx.Client(transport=httpx.MockTransport(stamp))
    with patch("odoo.addons.l10n_do_timbro.models.client.shared_http_client", return_value=client):
        yield stamp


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

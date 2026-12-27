import hashlib
import json
import re
from contextlib import contextmanager
from xml.sax.saxutils import escape

import httpx
from odoo.addons.l10n_do_timbro.mapping.values import BILLING_INDICATORS
from odoo.addons.timbro.tests.common import (
    ISSUER_TAX_ID,
    WEBHOOK_SECRET,
    business,
    connect_signed_in,
    connect_timbro,
    routed_to,
    sign_in,
)
from odoo.addons.timbro.tests.common import FakeTimbro as FakeTimbroBusiness

__all__ = ["ISSUER_TAX_ID", "WEBHOOK_SECRET", "business", "connect_signed_in", "connect_timbro", "sign_in"]


def signed_xml(request, modified_number=None, issuer_tax_id=ISSUER_TAX_ID):
    """The signed e-CF of a request: the fields a printed e-CF repeats, as Timbro signs them."""
    # The DGII grants E32 and E34 sequences without an expiry.
    id_doc = (
        "" if request["type"] in {"E32", "E34"} else "<FechaVencimientoSecuencia>31-12-2027</FechaVencimientoSecuencia>"
    )
    buyer = request.get("buyer") or {}
    buyer_section = (
        f"<Comprador><RNCComprador>{buyer['taxId']}</RNCComprador>"
        f"<RazonSocialComprador>{escape(buyer['legalName'])}</RazonSocialComprador></Comprador>"
        if buyer.get("taxId")
        else ""
    )
    reference = (
        f"<InformacionReferencia><NCFModificado>{modified_number}</NCFModificado>"
        f"<CodigoModificacion>{request['modificationCode']}</CodigoModificacion></InformacionReferencia>"
        if modified_number
        else ""
    )
    # Timbro numbers the items in request order, each with the IndicadorFacturacion of its tax kind.
    items = "".join(
        f"<Item><NumeroLinea>{number}</NumeroLinea>"
        + (
            f"<IndicadorFacturacion>{BILLING_INDICATORS[item['tax']['kind']]}</IndicadorFacturacion>"
            if "tax" in item
            else ""
        )
        + "</Item>"
        for number, item in enumerate(request.get("items", []), start=1)
    )
    return (
        f"<ECF><Encabezado><IdDoc>{id_doc}</IdDoc><Emisor><RNCEmisor>{issuer_tax_id}</RNCEmisor>"
        "<RazonSocialEmisor>Colmado Timbro</RazonSocialEmisor><NombreComercial>Colmado El Conde</NombreComercial>"
        "<DireccionEmisor>Calle El Conde 101, Zona Colonial</DireccionEmisor><FechaEmision>01-10-2026</FechaEmision>"
        f"</Emisor>{buyer_section}</Encabezado><DetallesItems>{items}</DetallesItems>{reference}</ECF>"
    ).encode()


PDF = b"%PDF-1.7\n"
FILE_HEADERS = {"timbro-file-created-at": "2026-10-01T12:00:00.000Z", "timbro-certificate-sha256": "c" * 64}


def invoice_fixture(**overrides):
    """Build a Stage 3 `/v1` accepted Invoice fixture for `FakeTimbro`."""
    invoice = {
        "acceptedAt": "2026-10-01T12:00:00Z",
        "additionalInformation": None,
        "buyer": {"kind": "anonymous"},
        "buyerDeliveryReadiness": {"status": "ready"},
        "collection": {
            "invoiced": {"currency": "DOP", "value": "118.00"},
            "collected": {"currency": "DOP", "value": "0.00"},
            "reserved": {"currency": "DOP", "value": "0.00"},
            "available": {"currency": "DOP", "value": "118.00"},
            "status": "free",
        },
        "corrections": [],
        "createdAt": "2026-10-01T12:00:00Z",
        "currency": "DOP",
        "diagnostics": [],
        "environment": "sandbox",
        "exchangeRate": None,
        "foreignPayment": None,
        "governmentEligibility": None,
        "items": [],
        "latestEvent": None,
        "originalInvoiceId": None,
        "paymentTerms": None,
        "referenceInformation": None,
        "replacesInvoiceId": None,
        "status": "accepted",
        "supplier": None,
        "totals": None,
        "updatedAt": "2026-10-01T12:00:00Z",
    }
    invoice.update(overrides)
    return invoice


def problem(status, code, path="/x"):
    """A Timbro Problem response refusing one request field."""
    return httpx.Response(
        status,
        json={
            "code": code,
            "title": "Invalid request",
            "errors": [{"path": path, "code": "invalid", "message": "x"}],
        },
    )


class FakeTimbro(FakeTimbroBusiness):
    """The Timbro API behind `httpx.MockTransport`, so tests run the real Invoices SDK.

    Every invoice it receives is accepted for the business the sending client acts for, with that business's next
    e-NCF and ready XML and PDF, and only that business reads it again. Set `refusal` to an `httpx.Response` to
    answer invoice creation with it instead, or `invoice_overrides` to change the invoices it creates, such as their
    status. `replaced` lists the invoices that a replacement named.
    """

    def __init__(self):
        super().__init__()
        self.deliveries = {}
        self.delivery_state = "submitted"
        self.invoices = {}
        self.created = []
        self.refusal = None
        self.invoice_overrides = {}
        self.recorded_sequences = []
        self.replaced = []
        self.signed_files = {}

    def __call__(self, request):
        path, method = request.url.path, request.method
        if path.startswith("/v1/invoices") and (refused := self.authorized(request)):
            return refused
        if method == "POST" and path == "/v1/business/record-sequences":
            if "sequences:live" not in self.scopes_of(request):
                return problem(403, "operation_not_permitted")
            self.recorded_sequences.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={"object": "business_sequence_recording", "sequences": [], "business": self.business},
            )
        if method == "POST" and path == "/v1/invoices":
            return self.refusal or self._accept(json.loads(request.content), self.rnc_of(request))
        match = re.fullmatch(r"/v1/invoices/([^/]+)/replacements", path)
        if method == "POST" and match and self._owns(request, match[1]):
            self.replaced.append(match[1])
            return self._accept(json.loads(request.content), self.rnc_of(request), replacesInvoiceId=match[1])
        if method == "GET" and path == "/v1/invoices":
            reference = request.url.params.get("invoiceReference")
            found = [
                invoice
                for invoice in self.invoices.values()
                if invoice["invoiceReference"] == reference and self._owns(request, invoice["id"])
            ]
            return httpx.Response(200, json={"object": "list", "data": found, "hasMore": False, "nextCursor": None})
        match = re.fullmatch(r"/v1/invoices/([^/]+)/deliveries(?:/([^/]+))?", path)
        if match and self._owns(request, match[1]):
            if method == "POST":
                delivery_id = f"delivery_{len(self.deliveries) + 1:025d}"
                self.deliveries[delivery_id] = {"invoiceId": match[1], **json.loads(request.content)}
                return httpx.Response(201, json=self._delivery(delivery_id))
            if method == "GET" and match[2] in self.deliveries:
                return httpx.Response(200, json=self._delivery(match[2]))
        match = re.fullmatch(r"/v1/invoices/([^/]+)(?:/files/(xml|pdf))?", path)
        if method == "GET" and match and self._owns(request, match[1]):
            invoice = self.invoices[match[1]]
            if not match[2]:
                return httpx.Response(200, json=invoice)
            return self._file(invoice, match[2])
        return super().__call__(request)

    def _owns(self, request, invoice_id):
        """Whether the invoice exists and belongs to the business the request's client acts for."""
        invoice = self.invoices.get(invoice_id)
        return bool(invoice) and invoice["issuerTaxId"] == self.rnc_of(request)

    def _accept(self, request, issuer_tax_id, **resource):
        self.created.append(request)
        sequence = len(self.created)
        # Each business numbers its own e-CF.
        number = 1 + sum(invoice["issuerTaxId"] == issuer_tax_id for invoice in self.invoices.values())
        invoice_type = request["type"]
        original = self.invoices.get(request.get("originalInvoiceId"))
        # A note names the buyer of its original, as Timbro reads it from the original it retains.
        signed = {"buyer": original["buyer"], **request} if original else request
        xml = signed_xml(signed, original and original["fiscalIdentity"]["eNcf"], issuer_tax_id)
        # The SDK's own Invoice fixture keeps this fake on the published contract.
        invoice = invoice_fixture(
            id=f"00000000-0000-4000-8000-{sequence:012d}",
            invoiceReference=request["invoiceReference"],
            type=invoice_type,
            issuerTaxId=issuer_tax_id,
            currency=request["currency"],
            buyer=request.get("buyer") or {"kind": "anonymous"},
            items=request["items"],
            paymentTerms=request.get("paymentTerms"),
            source={**request["source"], "contentSha256": "d" * 64},
            fiscalIdentity={
                "type": invoice_type,
                "eNcf": f"{invoice_type}{number:010d}",
                "signature": {
                    "signedAt": "2026-10-01T08:00:00-04:00",
                    "securityCode": "Ab3+9z",
                    "verificationUrl": f"https://ecf.dgii.gov.do/testecf/ConsultaTimbre?ENCF={invoice_type}{number:010d}",
                },
            },
            files={
                "xml": {
                    "status": "ready",
                    "sha256": _sha256(xml),
                    "byteLength": len(xml),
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
                    "signedSourceSha256": _sha256(xml),
                },
            },
            **resource,
        )
        invoice.update(self.invoice_overrides)
        self.invoices[invoice["id"]] = invoice
        self.signed_files[invoice["id"]] = xml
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
        xml = self.signed_files[invoice["id"]]
        content = xml if kind == "xml" else PDF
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
                    "timbro-signed-source-sha256": _sha256(xml),
                }
            )
        media_type = "application/xml" if kind == "xml" else "application/pdf"
        return httpx.Response(200, content=content, headers={**headers, "content-type": media_type})


def _sha256(content):
    return hashlib.sha256(content).hexdigest()


@contextmanager
def fake_timbro():
    """Route every Timbro Invoices SDK call in the block to a new `FakeTimbro`."""
    with routed_to(FakeTimbro()) as timbro:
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
